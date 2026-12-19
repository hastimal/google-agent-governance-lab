#!/usr/bin/env python3
"""Robust creation of Agent Gateway token-management policies (02-cost infra).

Primary path: the documented ``gcloud alpha network-security token-*-policies import``.
Fallback (only for CLI-surface / ``Method not found`` failures, and only if enabled):
the documented REST endpoint
``networksecurity.googleapis.com/v1alpha1/projects/P/locations/L/token{Aggregation,Budget}Policies``,
with the long-running operation polled to completion.

Failures are classified, never swallowed:
  cli_surface         the gcloud command/group does not exist in this gcloud install
  method_unavailable  the backend reports NOT_FOUND "Method not found" (Preview API not enabled
                      for the project, or not yet rolled out)
  iam                 403 / PERMISSION_DENIED
  schema              400 / INVALID_ARGUMENT / validation errors in the policy body
  other               anything else (network, 5xx, operation timeout, ...)

Usage:
  token_policy.py apply --kind aggregation|budget --name NAME --project P --location L \
                        --source rendered.yaml [--no-rest-fallback]
  token_policy.py describe --kind ... --name ... --project ... --location ...   (JSON; exit 20 = absent)
stdout (machine-readable, last lines):  existed=yes|no   applied-via=gcloud|rest
exit codes: 0 ok, 10 cli_surface, 11 method_unavailable, 12 iam, 13 schema, 14 other
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

API = "https://networksecurity.googleapis.com/v1alpha1"
KINDS = {
    "aggregation": ("token-aggregation-policies", "tokenAggregationPolicies",
                    "tokenAggregationPolicyId"),
    "budget": ("token-budget-policies", "tokenBudgetPolicies", "tokenBudgetPolicyId"),
}
EXIT = {"ok": 0, "cli_surface": 10, "method_unavailable": 11, "iam": 12, "schema": 13,
        "other": 14}

CLI_SURFACE_HINTS = ("invalid choice", "is not a valid command", "unrecognized arguments",
                     "command not found", "not available in this release",
                     "you do not currently have this command group installed")
SCHEMA_HINTS = ("invalid_argument", "invalid value", "unknown name", "cannot find field",
                "failed_precondition", "validation", "invalid json payload", "required field")


class PolicyError(Exception):
    def __init__(self, category: str, message: str, source: str):
        super().__init__(message)
        self.category, self.message, self.source = category, message, source


def classify(message: str, http_status: int | None = None) -> str:
    m = (message or "").lower()
    if any(h in m for h in CLI_SURFACE_HINTS):
        return "cli_surface"
    if "method not found" in m:
        return "method_unavailable"
    if http_status == 403 or "permission_denied" in m or "permission denied" in m \
            or ("403" in m and "forbidden" in m):
        return "iam"
    if http_status == 400 or any(h in m for h in SCHEMA_HINTS):
        return "schema"
    if http_status == 404 and "not_found" in m and "method" in m:
        return "method_unavailable"
    return "other"


# ---- YAML -> JSON -----------------------------------------------------------------------------
def load_policy(path: str) -> dict:
    """Parse the rendered policy YAML safely (yaml.safe_load) and validate its shape."""
    try:
        import yaml
    except ImportError as exc:  # pragma: no cover - environment specific
        raise PolicyError("other", "PyYAML is required for the REST fallback "
                          "(pip install pyyaml, or run with the repo .venv)", "local") from exc
    with open(path, encoding="utf-8") as fh:
        body = yaml.safe_load(fh)
    if not isinstance(body, dict) or "target" not in body:
        raise PolicyError("schema", f"{path}: policy must be a mapping with a 'target'", "local")
    for placeholder in ("PROJECT_ID", "REGION", "GATEWAY_NAME"):
        if placeholder in json.dumps(body):
            raise PolicyError("schema", f"{path}: unrendered placeholder {placeholder}", "local")
    return body


# ---- transports (injectable for tests) ----------------------------------------------------------
@dataclass
class Result:
    code: int
    out: str
    err: str


def run_cmd(cmd: list[str]) -> Result:
    p = subprocess.run(cmd, capture_output=True, text=True)
    return Result(p.returncode, p.stdout, p.stderr)


def http_request(method: str, url: str, token: str, project: str,
                 body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json",
        "x-goog-user-project": project})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode() or "{}"
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace") or "{}"
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"error": {"code": e.code, "message": raw}}


def _err_text(payload: dict) -> str:
    e = payload.get("error", {}) if isinstance(payload, dict) else {}
    return f"{e.get('status', '')} {e.get('message', '')}".strip() or json.dumps(payload)


# ---- core -------------------------------------------------------------------------------------
class PolicyApplier:
    def __init__(self, kind: str, name: str, project: str, location: str, source: str,
                 rest_fallback: bool = True, run: Callable = run_cmd,
                 http: Callable = http_request, sleep: Callable = time.sleep,
                 poll_interval: float = 3.0, poll_timeout: float = 600.0,
                 log: Callable[[str], None] = lambda s: print(s, file=sys.stderr)):
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {list(KINDS)}")
        self.kind, self.name, self.project, self.location = kind, name, project, location
        self.source, self.rest_fallback = source, rest_fallback
        self.run, self.http, self.sleep, self.log = run, http, sleep, log
        self.poll_interval, self.poll_timeout = poll_interval, poll_timeout
        self.group, self.collection, self.id_param = KINDS[kind]
        self._token: str | None = None

    # -- helpers
    @property
    def parent(self) -> str:
        return f"projects/{self.project}/locations/{self.location}"

    def _gcloud(self, verb: str, *extra: str) -> Result:
        return self.run(["gcloud", "alpha", "network-security", self.group, verb, self.name,
                         f"--location={self.location}", f"--project={self.project}", *extra])

    def token(self) -> str:
        if self._token is None:
            r = self.run(["gcloud", "auth", "print-access-token"])
            if r.code != 0 or not r.out.strip():
                raise PolicyError("iam", f"cannot obtain access token: {r.err.strip()}", "rest")
            self._token = r.out.strip()
        return self._token

    # -- existence
    def exists(self) -> bool:
        r = self._gcloud("describe", "--format=value(name)")
        if r.code == 0:
            return True
        cat = classify(r.err)
        if cat in ("cli_surface", "method_unavailable") and self.rest_fallback:
            status, payload = self.http("GET", f"{API}/{self.parent}/{self.collection}/{self.name}",
                                        self.token(), self.project)
            if status == 200:
                return True
            if status == 404 and "method not found" not in _err_text(payload).lower():
                return False
            # unavailable/forbidden -> unknown; apply() will surface the real error
        return False

    # -- describe (JSON), same fallback strategy
    def describe(self) -> dict | None:
        """Return the policy as a dict, None if it does not exist; raise PolicyError otherwise."""
        r = self._gcloud("describe", "--format=json")
        if r.code == 0:
            return json.loads(r.out or "{}")
        cat = classify(r.err)
        if "not_found" in r.err.lower() and cat == "other":
            return None
        if cat not in ("cli_surface", "method_unavailable") or not self.rest_fallback:
            raise PolicyError(cat, r.err.strip(), "gcloud")
        status, payload = self.http("GET", f"{API}/{self.parent}/{self.collection}/{self.name}",
                                    self.token(), self.project)
        if status == 200:
            return payload
        text = _err_text(payload)
        if status == 404 and "method not found" not in text.lower():
            return None
        rcat = classify(text, status)
        if cat == rcat == "method_unavailable":
            raise PolicyError("method_unavailable", "BOTH gcloud and REST v1alpha1 report "
                              "'Method not found': the token-management Preview API is likely "
                              f"not available for project {self.project}.", "gcloud+rest")
        raise PolicyError(rcat, text, "rest")

    # -- delete, same fallback strategy
    def delete(self) -> str:
        r = self._gcloud("delete", "--quiet")
        if r.code == 0:
            return "gcloud"
        cat = classify(r.err)
        if cat not in ("cli_surface", "method_unavailable") or not self.rest_fallback:
            raise PolicyError(cat, r.err.strip(), "gcloud")
        status, payload = self.http("DELETE", f"{API}/{self.parent}/{self.collection}/{self.name}",
                                    self.token(), self.project)
        if status >= 300:
            raise PolicyError(classify(_err_text(payload), status), _err_text(payload), "rest")
        self._wait(payload)
        return "rest"

    # -- apply
    def apply(self) -> str:
        r = self._gcloud("import", f"--source={self.source}", "--quiet")
        if r.code == 0:
            self.log(f"  ✔ {self.collection}/{self.name} applied via gcloud alpha")
            return "gcloud"
        cat = classify(r.err)
        self.log(f"  ! gcloud alpha {self.group} import failed [{cat}]: {r.err.strip()[:300]}")
        if cat not in ("cli_surface", "method_unavailable"):
            raise PolicyError(cat, r.err.strip(), "gcloud")
        if not self.rest_fallback:
            raise PolicyError(cat, r.err.strip() + " (REST fallback disabled)", "gcloud")
        self.log(f"  → retrying via REST {API}/{self.parent}/{self.collection}")
        try:
            self._apply_rest()
        except PolicyError as e:
            if cat == "method_unavailable" and e.category == "method_unavailable":
                raise PolicyError("method_unavailable", (
                    "BOTH gcloud and the REST v1alpha1 endpoint report 'Method not found' for "
                    f"{self.collection}. The token-management Preview API is most likely not "
                    f"available for project {self.project} (not allowlisted / not rolled out in "
                    f"{self.location}). Request Preview access or check the release notes; the "
                    "policy was NOT created."), "gcloud+rest") from e
            raise
        self.log(f"  ✔ {self.collection}/{self.name} applied via REST v1alpha1")
        return "rest"

    def _apply_rest(self) -> None:
        body = load_policy(self.source)
        url = f"{API}/{self.parent}/{self.collection}?{self.id_param}={self.name}"
        status, payload = self.http("POST", url, self.token(), self.project, body)
        if status == 409:  # already exists -> update (import semantics = upsert)
            mask = ",".join(sorted(k for k in body if k != "name"))
            url = f"{API}/{self.parent}/{self.collection}/{self.name}?updateMask={mask}"
            status, payload = self.http("PATCH", url, self.token(), self.project, body)
        if status >= 300:
            raise PolicyError(classify(_err_text(payload), status), _err_text(payload), "rest")
        self._wait(payload)

    def _wait(self, op: dict) -> None:
        """Poll a long-running operation until done; raise on operation error."""
        deadline = self.poll_timeout
        while not op.get("done"):
            name = op.get("name")
            if not name:
                raise PolicyError("other", f"unexpected REST response (no operation): {op}", "rest")
            if deadline <= 0:
                raise PolicyError("other", f"operation {name} not done after "
                                  f"{self.poll_timeout:.0f}s", "rest")
            self.sleep(self.poll_interval)
            deadline -= self.poll_interval
            status, op = self.http("GET", f"{API}/{name}", self.token(), self.project)
            if status >= 300:
                raise PolicyError(classify(_err_text(op), status), _err_text(op), "rest")
        if "error" in op:
            err = op["error"]
            code = err.get("code")
            http = {7: 403, 3: 400, 9: 400, 5: 404, 12: 404}.get(code)
            raise PolicyError(classify(f"{err.get('message', '')}", http),
                              f"operation failed: {err}", "rest")


def probe_access(project: str, location: str, run: Callable = run_cmd,
                 http: Callable = http_request) -> tuple[str, str]:
    """Read-only check of Token Management API availability (LIST aggregation policies).

    Returns (status, detail) with status in AVAILABLE | UNAVAILABLE_METHOD |
    PERMISSION_DENIED | ERROR. gcloud alpha first; REST v1alpha1 on CLI-surface /
    Method-not-found. Never changes anything and never selects an enforcement mode.
    """
    r = run(["gcloud", "alpha", "network-security", "token-aggregation-policies", "list",
             f"--location={location}", f"--project={project}", "--format=value(name)"])
    if r.code == 0:
        return "AVAILABLE", "gcloud alpha list succeeded"
    gcat = classify(r.err)
    if gcat not in ("cli_surface", "method_unavailable"):
        return _probe_status(gcat), f"gcloud: {r.err.strip()[:300]}"
    t = run(["gcloud", "auth", "print-access-token"])
    if t.code != 0 or not t.out.strip():
        return "ERROR", f"gcloud: {r.err.strip()[:200]}; cannot get access token for REST"
    status, payload = http("GET", f"{API}/projects/{project}/locations/{location}/"
                           "tokenAggregationPolicies", t.out.strip(), project)
    if status == 200:
        return "AVAILABLE", "REST v1alpha1 list succeeded (gcloud surface unavailable)"
    rcat = classify(_err_text(payload), status)
    detail = f"gcloud: {r.err.strip()[:200]} | REST {status}: {_err_text(payload)[:200]}"
    return _probe_status(rcat), detail


def _probe_status(category: str) -> str:
    return {"method_unavailable": "UNAVAILABLE_METHOD", "iam": "PERMISSION_DENIED"}.get(
        category, "ERROR")


PROBE_EXIT = {"AVAILABLE": 0, "UNAVAILABLE_METHOD": 3, "PERMISSION_DENIED": 4, "ERROR": 5}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("probe", help="check Token Management API access (read-only)")
    pr.add_argument("--project", required=True)
    pr.add_argument("--location", required=True)
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "probe":
        a0 = p.parse_args(argv)
        status, detail = probe_access(a0.project, a0.location)
        print(detail, file=sys.stderr)
        print(status)
        return PROBE_EXIT[status]
    a = sub.add_parser("apply")
    a.add_argument("--kind", required=True, choices=list(KINDS))
    a.add_argument("--name", required=True)
    a.add_argument("--project", required=True)
    a.add_argument("--location", required=True)
    a.add_argument("--source", required=True)
    a.add_argument("--no-rest-fallback", action="store_true")
    d = sub.add_parser("describe", help="print policy JSON (exit 20 if it does not exist)")
    for flag in ("--kind", "--name", "--project", "--location"):
        d.add_argument(flag, required=True, **({"choices": list(KINDS)} if flag == "--kind" else {}))
    d.add_argument("--no-rest-fallback", action="store_true")
    x = sub.add_parser("delete")
    for flag in ("--kind", "--name", "--project", "--location"):
        x.add_argument(flag, required=True, **({"choices": list(KINDS)} if flag == "--kind" else {}))
    x.add_argument("--no-rest-fallback", action="store_true")
    args = p.parse_args(argv)
    ap = PolicyApplier(args.kind, args.name, args.project, args.location,
                       getattr(args, "source", ""), rest_fallback=not args.no_rest_fallback)
    if args.cmd == "delete":
        try:
            print(f"deleted-via={ap.delete()}")
            return 0
        except PolicyError as e:
            print(f"ERROR [{e.category}] ({e.source}): {e.message}", file=sys.stderr)
            return EXIT[e.category]
    if args.cmd == "describe":
        try:
            pol = ap.describe()
        except PolicyError as e:
            print(f"ERROR [{e.category}] ({e.source}): {e.message}", file=sys.stderr)
            return EXIT[e.category]
        if pol is None:
            print(f"{args.kind} policy {args.name} not found", file=sys.stderr)
            return 20
        print(json.dumps(pol))
        return 0
    try:
        existed = ap.exists()
        via = ap.apply()
    except PolicyError as e:
        print(f"ERROR [{e.category}] ({e.source}): {e.message}", file=sys.stderr)
        return EXIT[e.category]
    print(f"existed={'yes' if existed else 'no'}")
    print(f"applied-via={via}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
