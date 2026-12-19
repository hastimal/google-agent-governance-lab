#!/usr/bin/env python3
"""Validate exported Secure Web Proxy resources and Agent Gateway URIs (02-cost infra).

The installed gcloud exposes only import/export/list/delete for
``network-security gateway-security-policies`` (and ``... rules``), so verification works on
``export --destination`` output, never ``describe``.

Usage (prints one problem per line on stdout; exit 0 = OK, 1 = problems, 2 = usage/parse):
  swp_check.py policy FILE --project P --region R --name POLICY
  swp_check.py rule   FILE --project P --region R --policy POLICY --name RULE
  swp_check.py gateway-ref FILE --project P --region R --swp SWP [--project-number N]
               (Agent Gateway JSON/YAML; prints "OK <matched form>" on success)
  swp_check.py normalize URI
"""

from __future__ import annotations

import argparse
import re
import sys

PREFIXES = (
    "//networkservices.googleapis.com/",
    "//networksecurity.googleapis.com/",
    "https://networkservices.googleapis.com/v1/",
    "https://networkservices.googleapis.com/v1beta1/",
    "https://networksecurity.googleapis.com/v1/",
)


def normalize(uri: str) -> str:
    """Canonical service-prefixed or URL forms -> 'projects/P/locations/R/...'."""
    u = (uri or "").strip().strip('"').strip("'")
    for p in PREFIXES:
        if u.startswith(p):
            u = u[len(p):]
            break
    return u.strip("/")


def _load(path: str):
    import yaml

    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def check_policy(doc: dict, project: str, region: str, name: str) -> list[str]:
    want = f"projects/{project}/locations/{region}/gatewaySecurityPolicies/{name}"
    got = doc.get("name") if isinstance(doc, dict) else None
    if not got:
        return []  # some exports omit `name`; a successful export of NAME already proves existence
    probs = []
    n = normalize(got)
    if n != want:
        probs.append(f"policy name '{n}' != expected '{want}'")
    m = re.match(r"projects/[^/]+/locations/([^/]+)/", n)
    if not m or m.group(1) != region:
        probs.append(f"policy location '{m.group(1) if m else '?'}' != expected '{region}'")
    return probs


def check_rule(doc: dict, project: str, region: str, policy: str, name: str) -> list[str]:
    probs = []
    if not isinstance(doc, dict):
        return ["rule export is empty or not a mapping"]
    if doc.get("name"):
        want = (f"projects/{project}/locations/{region}/gatewaySecurityPolicies/{policy}"
                f"/rules/{name}")
        if normalize(doc["name"]) != want:
            probs.append(f"rule name '{normalize(doc['name'])}' != expected '{want}'")
    if str(doc.get("basicProfile", "")).upper() != "ALLOW":
        probs.append(f"basicProfile is '{doc.get('basicProfile')}', expected ALLOW")
    if doc.get("enabled") is not True:
        probs.append(f"enabled is '{doc.get('enabled')}', expected true")
    host = f"{region}-aiplatform.googleapis.com"
    matcher = str(doc.get("sessionMatcher", ""))
    hosts = re.findall(r"host\(\)\s*==\s*['\"]([^'\"]+)['\"]", matcher)
    if host not in hosts:
        probs.append(f"sessionMatcher '{matcher}' does not match host() == '{host}'")
    return probs


def expected_gateway_refs(project: str, region: str, swp: str,
                          project_number: str | None = None) -> dict[str, str]:
    """Equivalent full SWP paths. The Agent Gateway API may canonicalize the project ID to
    the project NUMBER when the resource is read back, so both forms are valid."""
    refs = {f"projects/{project}/locations/{region}/gateways/{swp}": "project ID"}
    if project_number and project_number != project:
        refs[f"projects/{project_number}/locations/{region}/gateways/{swp}"] = (
            f"canonicalized project number {project_number}")
    return refs


def match_gateway_ref(doc: dict, project: str, region: str, swp: str,
                      project_number: str | None = None) -> tuple[str | None, list[str]]:
    """Return (matched-form-description, problems). Compares COMPLETE normalized paths."""
    sm = (doc or {}).get("selfManaged") if isinstance(doc, dict) else None
    if not isinstance(sm, dict):
        return None, ["Agent Gateway is not selfManaged"]
    refs = expected_gateway_refs(project, region, swp, project_number)
    uris = [normalize(u) for u in sm.get("resourceUris", []) or []]
    for u in uris:
        if u in refs:
            return refs[u], []
    return None, [f"selfManaged.resourceUris {uris} match none of {sorted(refs)}"]


def check_gateway_ref(doc: dict, project: str, region: str, swp: str,
                      project_number: str | None = None) -> list[str]:
    return match_gateway_ref(doc, project, region, swp, project_number)[1]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("policy", "rule", "gateway-ref"):
        s = sub.add_parser(cmd)
        s.add_argument("file")
        s.add_argument("--project", required=True)
        s.add_argument("--region", required=True)
        if cmd == "policy":
            s.add_argument("--name", required=True)
        elif cmd == "rule":
            s.add_argument("--policy", required=True)
            s.add_argument("--name", required=True)
        else:
            s.add_argument("--swp", required=True)
            s.add_argument("--project-number", default=None)
    n = sub.add_parser("normalize")
    n.add_argument("uri")
    a = p.parse_args(argv)
    if a.cmd == "normalize":
        print(normalize(a.uri))
        return 0
    try:
        doc = _load(a.file)
    except Exception as exc:  # noqa: BLE001
        print(f"cannot parse {a.file}: {exc}")
        return 2
    if a.cmd == "policy":
        probs = check_policy(doc, a.project, a.region, a.name)
    elif a.cmd == "rule":
        probs = check_rule(doc, a.project, a.region, a.policy, a.name)
    else:
        matched, probs = match_gateway_ref(doc, a.project, a.region, a.swp, a.project_number)
        if not probs:
            print(f"OK {matched}")
            return 0
    for pr in probs:
        print(pr)
    return 1 if probs else 0


if __name__ == "__main__":
    sys.exit(main())
