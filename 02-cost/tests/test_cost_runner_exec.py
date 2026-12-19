"""run_governed.sh: Deployment + kubectl exec (no Job), sequential scenarios, result collection.
kubectl/gcloud are stubbed; `kubectl exec` runs the REAL cost_lab CLI in dry-run mode so the
JSON report markers are genuine. All files go to tmp dirs."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1] / "infra"
MODULE = INFRA.parent
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")

KUBECTL = r"""#!/bin/bash
echo "$*" >> "$T/kubectl.log"
case "$1" in
  exec)
    [ -n "${EXEC_FAIL:-}" ] && { echo "boom" >&2; exit 1; }
    while [ "$1" != "--" ]; do shift; done; shift
    args=()
    for a in "$@"; do
      case "$a" in python) args+=("$PY");; /tmp/results) args+=("$T/podout");; *) args+=("$a");; esac
    done
    cd "$MODULE" && "${args[@]}" --dry-run -q
    exit $?;;
  apply) cp "$3" "$T/applied.yaml";;
  rollout) exit 0;;
esac
case "$*" in
  *"get namespace"*) echo ambient;;
  *"get gcpegresspolicy"*) exit 0;;
  *"get pods"*) echo cost-lab-runner-7d9f-abcde;;
esac
"""
GCLOUD = "#!/bin/bash\ncase \"$*\" in *'auth list'*) echo t@x;; esac\nexit 0\n"


def _run(tmp_path, arg, mode="lab", **extra):
    for name, body in (("kubectl", KUBECTL), ("gcloud", GCLOUD)):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "T": str(tmp_path),
           "PY": sys.executable, "MODULE": str(MODULE), "PROJECT_ID": "demo",
           "PROJECT_NUMBER": "160827117460", "IMAGE": "img", "COST_LAB_ENFORCEMENT_MODE": mode,
           "COST_LAB_STATE_DIR": str(tmp_path / "state"), "COST_LAB_BUILD_DIR": str(tmp_path / "build"),
           "COST_LAB_RESULTS_DIR": str(tmp_path / "results"), **extra}
    env.pop("ATTRIBUTION_CONFIRMED", None) if "ATTRIBUTION_CONFIRMED" not in extra else None
    r = subprocess.run(["bash", "run_governed.sh", arg], cwd=INFRA, env=env,
                       capture_output=True, text=True, timeout=120)
    calls = (tmp_path / "kubectl.log").read_text() if (tmp_path / "kubectl.log").exists() else ""
    return r, calls


def test_runs_all_scenarios_sequentially_via_exec(tmp_path):
    r, calls = _run(tmp_path, "all")
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    execs = [l for l in calls.splitlines() if l.startswith("exec ")]
    assert [l.split("--scenario ")[1].split()[0] for l in execs] == \
        ["normal", "repetitive", "retry_loop", "runaway"]
    for l in execs:
        assert l.startswith("exec cost-lab-runner-7d9f-abcde -n cost-lab -c cost-lab -- env "
                            "COST_LAB_ENFORCEMENT_MODE=lab ")
        assert "python -m cost_lab run --mode governed" in l and "--emit-json" in l
    assert "job" not in calls.lower(), "no Kubernetes Job may be created for governed runs"
    assert "rollout status deployment/cost-lab-runner" in calls


def test_applies_workload_identity_deployment_by_default(tmp_path):
    r, _ = _run(tmp_path, "normal")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "identity_mode=workload" in r.stderr
    d = yaml.safe_load((tmp_path / "applied.yaml").read_text())
    assert d["kind"] == "Deployment" and d["metadata"]["labels"]["registry.gke.io/functional-type"] == "AGENT"
    assert d["spec"]["template"]["spec"]["serviceAccountName"] == "cost-lab-agent"
    ann = d["spec"]["template"]["metadata"].get("annotations") or {}
    assert "iam.gke.io/spiffe-identity-type" not in ann
    assert "iam.gke.io/identity" not in ann
    assert "iam.gke.io/inject-podcertificates" not in ann


def test_applies_agent_identity_deployment_when_opted_in(tmp_path):
    r, _ = _run(tmp_path, "normal", COST_LAB_IDENTITY_MODE="agent")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "unsupported in the preview environment" in r.stderr
    d = yaml.safe_load((tmp_path / "applied.yaml").read_text())
    ann = d["spec"]["template"]["metadata"]["annotations"]
    assert ann["iam.gke.io/identity"] == "spiffe://agents.global.proj-160827117460.system.id.goog/*"
    assert "iam.gke.io/inject-podcertificates" not in ann


def test_results_collected_into_results_structure(tmp_path):
    r, _ = _run(tmp_path, "runaway")
    assert r.returncode == 0, r.stderr[-2000:]
    dirs = list((tmp_path / "results").glob("*_gke-runaway"))
    assert len(dirs) == 1
    d = dirs[0]
    assert {p.name for p in d.iterdir()} == {"summary.json", "steps.jsonl", "steps.csv", "runner.log"}
    rep = json.loads((d / "summary.json").read_text())
    assert rep["collected_from"] == "gke-runner-exec" and rep["runs"][0]["scenario"] == "runaway"
    assert (tmp_path / "state" / "runner-runaway.log").exists()
    assert "VERDICT:" in r.stdout and "final_status" in r.stdout


def test_retry_loop_label_mapping(tmp_path):
    r, _ = _run(tmp_path, "retry_loop")
    assert r.returncode == 0
    assert list((tmp_path / "results").glob("*_gke-retry-loop"))
    assert (tmp_path / "state" / "runner-retry-loop.log").exists()


def test_exec_failure_is_reported_not_collected(tmp_path):
    r, _ = _run(tmp_path, "normal", EXEC_FAIL="1")
    assert r.returncode != 0 and "exited" in r.stderr
    assert not (tmp_path / "results").exists() or not list((tmp_path / "results").iterdir())


def test_native_all_requires_attribution(tmp_path):
    r, calls = _run(tmp_path, "all", mode="native")
    assert r.returncode != 0 and "ATTRIBUTION_CONFIRMED=yes" in r.stderr
    assert "exec " not in calls


def test_invalid_argument(tmp_path):
    r, _ = _run(tmp_path, "everything")
    assert r.returncode != 0 and "|all>" in r.stderr


def test_collect_results_default_logfile_and_missing(tmp_path):
    env = {**os.environ, "PROJECT_ID": "demo", "COST_LAB_STATE_DIR": str(tmp_path / "state"),
           "COST_LAB_RESULTS_DIR": str(tmp_path / "results")}
    r = subprocess.run(["bash", "collect_results.sh", "normal"], cwd=INFRA, env=env,
                       capture_output=True, text=True)
    assert r.returncode != 0 and "runner-normal.log" in r.stderr
