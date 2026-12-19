"""Offline tests: infra enforcement-mode behaviour (setup, verify, run guard, access probe)."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")

spec = importlib.util.spec_from_file_location("token_policy_probe", INFRA / "token_policy.py")
tp = importlib.util.module_from_spec(spec)
sys.modules["token_policy_probe"] = tp
spec.loader.exec_module(tp)


def _stub_python(tmp_path, rc=0, stdout="existed=no\napplied-via=gcloud"):
    """Fake LAB_PYTHON: logs argv, prints stdout, exits rc."""
    log = tmp_path / "py.log"
    s = tmp_path / "py"
    s.write_text(f"#!/bin/bash\necho \"$@\" >> {log}\nprintf '%s\\n' \"{stdout}\"\nexit {rc}\n")
    s.chmod(0o755)
    return s, log


def _bash(script, tmp_path, **env):
    full = {**os.environ, "PROJECT_ID": "demo", **{k: str(v) for k, v in env.items()}}
    pre = (f"source ./lib.sh; BUILD_DIR={tmp_path}/build; STATE_FILE={tmp_path}/state; "
           f"ACCESS_FILE={tmp_path}/access; ")
    return subprocess.run(["bash", "-c", pre + script], cwd=INFRA, env=full,
                          capture_output=True, text=True)


# ---------------- setup ----------------
def test_setup_lab_mode_skips_token_policies(tmp_path):
    py, log = _stub_python(tmp_path)
    r = _bash("setup_token_policies; echo rc=$?", tmp_path, COST_LAB_ENFORCEMENT_MODE="lab",
              LAB_PYTHON=py)
    assert "rc=0" in r.stdout
    assert "LAB ENFORCEMENT MODE: token budgets are enforced by the experiment controller, " \
           "not Google Agent Gateway." in r.stderr
    assert "SKIPPED TokenAggregationPolicy" in r.stderr
    assert not log.exists(), "lab mode must not call the token policy helper"
    assert not (tmp_path / "state").exists()


def test_setup_native_creates_aggregation_then_budget(tmp_path):
    py, log = _stub_python(tmp_path)
    r = _bash("setup_token_policies", tmp_path, COST_LAB_ENFORCEMENT_MODE="native", LAB_PYTHON=py)
    assert r.returncode == 0, r.stderr
    calls = log.read_text().splitlines()
    assert [c.split("--kind ")[1].split()[0] for c in calls] == ["aggregation", "budget"]
    state = (tmp_path / "state").read_text().split()
    assert state == ["token-aggregation-policy:cost-lab-aggregation",
                     "token-budget-policy:cost-lab-budget"]


@pytest.mark.parametrize("rc,msg", [(11, "method unavailable"), (12, "permission denied"),
                                    (13, "schema/validation"), (14, "failed")])
def test_setup_native_failure_is_fatal_and_never_falls_back(tmp_path, rc, msg):
    py, _ = _stub_python(tmp_path, rc=rc, stdout="")
    r = _bash("setup_token_policies; echo SHOULD-NOT-REACH", tmp_path,
              COST_LAB_ENFORCEMENT_MODE="native", LAB_PYTHON=py)
    assert r.returncode != 0 and "SHOULD-NOT-REACH" not in r.stdout
    assert msg in r.stderr
    assert "LAB ENFORCEMENT MODE" not in r.stderr, "native must never silently switch to lab"
    assert not (tmp_path / "state").exists()


def test_invalid_enforcement_mode(tmp_path):
    r = _bash("validate_enforcement_mode", tmp_path, COST_LAB_ENFORCEMENT_MODE="auto")
    assert r.returncode != 0 and "native or lab" in r.stderr


# ---------------- verify ----------------
VERIFY_HELPERS = ("FAILS=0; pass(){ echo PASS $*; }; fail(){ echo FAIL $*; FAILS=$((FAILS+1)); }; "
                  "skipped(){ echo SKIP $*; }; ")


def test_verify_lab_marks_policies_skipped_not_failed(tmp_path):
    py, log = _stub_python(tmp_path, rc=11, stdout="")
    r = _bash(VERIFY_HELPERS + "verify_token_policies; echo FAILS=$FAILS", tmp_path,
              COST_LAB_ENFORCEMENT_MODE="lab", LAB_PYTHON=py)
    assert "FAILS=0" in r.stdout
    skips = [l for l in r.stdout.splitlines() if l.startswith("SKIP ")]
    assert len(skips) == 2 and all("SKIPPED (Preview unavailable" in l for l in skips)
    assert not log.exists()


def test_verify_native_requires_policies(tmp_path):
    py, _ = _stub_python(tmp_path, rc=11, stdout="")
    r = _bash(VERIFY_HELPERS + "verify_token_policies; echo FAILS=$FAILS", tmp_path,
              COST_LAB_ENFORCEMENT_MODE="native", LAB_PYTHON=py)
    assert "FAILS=0" not in r.stdout and "method unavailable" in r.stdout
    assert "SKIP" not in r.stdout


def test_verify_native_passes_with_policies(tmp_path):
    target = "locations/us-central1/agentGateways/cost-governance-gateway"
    body = ('{\\"target\\":\\"' + target + '\\",\\"tokenPools\\":[\\"pool-normal\\",'
            '\\"pool-repetitive\\",\\"pool-retry\\",\\"pool-runaway\\"]}')
    py, _ = _stub_python(tmp_path, rc=0, stdout=body)
    r = _bash(VERIFY_HELPERS + "verify_token_policies; echo FAILS=$FAILS", tmp_path,
              COST_LAB_ENFORCEMENT_MODE="native", LAB_PYTHON=py)
    assert "FAILS=0" in r.stdout, r.stdout


# ---------------- job / flags ----------------
@pytest.mark.parametrize("access,mode,expected", [
    ("AVAILABLE", "lab", "true"), ("UNAVAILABLE_METHOD", "lab", "false"),
    ("PERMISSION_DENIED", "native", "false"), (None, "lab", "unknown"), (None, "native", "true"),
])
def test_native_token_policy_flag(tmp_path, access, mode, expected):
    if access:
        (tmp_path / "access").write_text(access + "\n")
    r = _bash("native_token_policy_flag", tmp_path, COST_LAB_ENFORCEMENT_MODE=mode)
    assert r.stdout.strip() == expected


def test_runner_renders_enforcement_env(tmp_path):
    (tmp_path / "access").write_text("UNAVAILABLE_METHOD\n")
    r = _bash(f"runner_vars; IMAGE=img; render manifests/runner_deployment.yaml {tmp_path}/d.yaml",
              tmp_path, COST_LAB_ENFORCEMENT_MODE="lab", PROJECT_NUMBER="1")
    assert r.returncode == 0, r.stderr
    import yaml

    d = yaml.safe_load((tmp_path / "d.yaml").read_text())
    env = {e["name"]: e["value"] for e in d["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["COST_LAB_ENFORCEMENT_MODE"] == "lab"
    assert env["COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE"] == "false"
    assert env["COST_LAB_GATEWAY_MODE"] == "regional_endpoint"


def test_exec_command_passes_mode_explicitly(tmp_path):
    (tmp_path / "access").write_text("UNAVAILABLE_METHOD\n")
    r = _bash("runner_vars; runner_exec_cmd runaway", tmp_path, COST_LAB_ENFORCEMENT_MODE="lab")
    assert r.stdout.split() == ["env", "COST_LAB_ENFORCEMENT_MODE=lab",
                                "COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE=false",
                                "COST_LAB_MODEL_LOCATION=global",
                                "GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN=false", "python", "-m",
                                "cost_lab", "run", "--mode", "governed", "--scenario", "runaway",
                                "--emit-json", "--out", "/tmp/results"]


# ---------------- run_governed attribution guard ----------------
def _run_governed(scenario, mode, tmp_path):
    env = {**os.environ, "COST_LAB_ENFORCEMENT_MODE": mode, "PROJECT_ID": "demo",
           "PATH": f"{tmp_path}:{os.environ['PATH']}", "COST_LAB_STATE_DIR": str(tmp_path / "s"),
           "COST_LAB_BUILD_DIR": str(tmp_path / "b")}
    env.pop("ATTRIBUTION_CONFIRMED", None)
    (tmp_path / "gcloud").write_text("#!/bin/bash\nexit 1\n")  # stop right after the guard
    (tmp_path / "gcloud").chmod(0o755)
    return subprocess.run(["bash", "run_governed.sh", scenario], cwd=INFRA, env=env,
                          capture_output=True, text=True)


def test_native_requires_attribution_confirmation(tmp_path):
    r = _run_governed("runaway", "native", tmp_path)
    assert r.returncode != 0 and "ATTRIBUTION_CONFIRMED=yes" in r.stderr


def test_lab_skips_attribution_guard_and_warns(tmp_path):
    r = _run_governed("runaway", "lab", tmp_path)
    assert "ATTRIBUTION_CONFIRMED" not in r.stderr
    assert "LAB ENFORCEMENT MODE" in r.stderr


# ---------------- access probe ----------------
class Fake:
    def __init__(self, list_result, token_ok=True, http=None):
        self.list_result, self.token_ok, self.http_resp = list_result, token_ok, http

    def run(self, cmd):
        if cmd[:3] == ["gcloud", "auth", "print-access-token"]:
            return tp.Result(0 if self.token_ok else 1, "TOKEN" if self.token_ok else "", "")
        assert "list" in cmd and "token-aggregation-policies" in cmd
        return self.list_result

    def http(self, method, url, token, project, body=None):
        assert method == "GET" and url.endswith("/locations/us-central1/tokenAggregationPolicies")
        return self.http_resp


MNF = "ERROR: NOT_FOUND: Method not found."


@pytest.mark.parametrize("gc,http,expected", [
    (tp.Result(0, "", ""), None, "AVAILABLE"),
    (tp.Result(1, "", MNF), (200, {}), "AVAILABLE"),
    (tp.Result(1, "", MNF), (404, {"error": {"code": 404, "message": "Method not found."}}),
     "UNAVAILABLE_METHOD"),
    (tp.Result(1, "", "PERMISSION_DENIED: no"), None, "PERMISSION_DENIED"),
    (tp.Result(1, "", MNF), (403, {"error": {"code": 403, "status": "PERMISSION_DENIED"}}),
     "PERMISSION_DENIED"),
    (tp.Result(1, "", "UNAVAILABLE: timeout"), None, "ERROR"),
    (tp.Result(1, "", MNF), (500, {"error": {"code": 500, "message": "boom"}}), "ERROR"),
])
def test_probe_access(gc, http, expected):
    f = Fake(gc, http=http)
    status, _ = tp.probe_access("demo", "us-central1", run=f.run, http=f.http)
    assert status == expected


def test_check_script_records_status_and_never_switches_mode(tmp_path):
    py, _ = _stub_python(tmp_path, rc=3, stdout="UNAVAILABLE_METHOD")
    (tmp_path / "gcloud").write_text("#!/bin/bash\necho tester@example.com\n")
    (tmp_path / "gcloud").chmod(0o755)
    env = {**os.environ, "PROJECT_ID": "demo", "LAB_PYTHON": str(py),
           "PATH": f"{tmp_path}:{os.environ['PATH']}", "COST_LAB_ENFORCEMENT_MODE": "native",
           "COST_LAB_STATE_DIR": str(tmp_path / "state")}
    r = subprocess.run(["bash", "check_token_policy_access.sh"], cwd=INFRA, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 3 and r.stdout.strip().splitlines()[-1] == "UNAVAILABLE_METHOD"
    assert (tmp_path / "state" / "token_policy_access.txt").read_text().strip() == "UNAVAILABLE_METHOD"
    assert "use COST_LAB_ENFORCEMENT_MODE=lab explicitly" in r.stderr
    assert "export" not in r.stdout
