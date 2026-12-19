"""Agent Identity for the governed workload: rendering, verification and the metadata smoke check."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1] / "infra"
PID, PNUM = "active-dahlia-518102-m3", "160827117460"
IDENT = f"spiffe://agents.global.proj-{PNUM}.system.id.goog/*"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


def _bash(script, tmp_path, **env):
    full = {**os.environ, "PROJECT_ID": PID, **{k: str(v) for k, v in env.items()}}
    pre = f"source ./lib.sh; ACCESS_FILE={tmp_path}/none; BUILD_DIR={tmp_path}/build; "
    return subprocess.run(["bash", "-c", pre + script], cwd=INFRA, env=full,
                          capture_output=True, text=True)


def _render(tmp_path, template, out="m.yaml"):
    r = _bash(f"job_vars normal; IMAGE=img; render {template} {tmp_path}/{out}", tmp_path,
              PROJECT_NUMBER=PNUM)
    assert r.returncode == 0, r.stderr
    return tmp_path / out


# ---------------- rendering ----------------
def test_job_pod_template_has_agent_identity(tmp_path):
    job = yaml.safe_load(_render(tmp_path, "cost_lab_job.yaml").read_text())
    ann = job["spec"]["template"]["metadata"]["annotations"]
    assert ann["iam.gke.io/spiffe-identity-type"] == "agent-identity"
    assert ann["iam.gke.io/identity"] == IDENT
    assert ann["iam.gke.io/inject-podcertificates"] == "true"
    assert ann["traffic.sidecar.istio.io/excludeOutboundIPRanges"] == "169.254.169.254/32"
    assert "annotations" not in job["metadata"]


def test_project_number_is_not_hard_coded():
    text = (INFRA / "cost_lab_job.yaml").read_text()
    assert PNUM not in text and "proj-${PROJECT_NUMBER}" in text
    assert PNUM not in (INFRA / "manifests/metadata_smoke_pod.yaml").read_text()


def test_smoke_pod_never_exposes_token(tmp_path):
    pod = yaml.safe_load(_render(tmp_path, "manifests/metadata_smoke_pod.yaml").read_text())
    assert pod["metadata"]["namespace"] == "cost-lab"
    assert pod["spec"]["serviceAccountName"] == "cost-lab-agent"
    assert pod["metadata"]["annotations"]["iam.gke.io/identity"] == IDENT
    args = pod["spec"]["containers"][0]["args"]
    assert args[args.index("-o") + 1] == "/dev/null", "token body must be discarded"
    assert args[args.index("-w") + 1] == "%{http_code}"
    assert any(a.endswith("/service-accounts/default/token") for a in args)


# ---------------- verification helpers ----------------
def test_check_annotations_ok_and_failures(tmp_path):
    f = _render(tmp_path, "cost_lab_job.yaml")
    ok = _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path, PROJECT_NUMBER=PNUM)
    assert ok.stdout.strip() == ""
    text = f.read_text()
    f.write_text(text.replace('iam.gke.io/inject-podcertificates: "true"\n', "")
                 .replace(IDENT, "spiffe://agents.global.proj-1.system.id.goog/*"))
    bad = _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path,
                PROJECT_NUMBER=PNUM)
    assert "inject-podcertificates" in bad.stdout and "iam.gke.io/identity" in bad.stdout


@pytest.mark.parametrize("num", ["", "active-dahlia", "12a3"])
def test_resolve_project_number_rejects_non_numeric(tmp_path, num):
    stub = tmp_path / "gcloud"
    stub.write_text(f"#!/bin/bash\necho '{num}'\n")
    stub.chmod(0o755)
    r = _bash("resolve_project_number; echo NUM=$PROJECT_NUMBER", tmp_path,
              PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert r.returncode != 0 and "project number" in r.stderr


def test_resolve_project_number_via_gcloud(tmp_path):
    stub = tmp_path / "gcloud"
    stub.write_text(f"#!/bin/bash\necho \"$*\" >> {tmp_path}/calls; echo {PNUM}\n")
    stub.chmod(0o755)
    r = _bash("resolve_project_number; expected_agent_identity", tmp_path,
              PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert r.stdout.strip() == IDENT
    assert f"projects describe {PID} --format=value(projectNumber)" in (tmp_path / "calls").read_text()


def test_verify_and_scripts_wire_agent_identity():
    v = (INFRA / "verify_gateway.sh").read_text()
    assert 'check_agent_identity_annotations "$BUILD_DIR/job-verify.yaml" pod_template' in v
    assert "resolve_project_number" in v and "check_metadata_auth.sh" in v
    assert "resolve_project_number" in (INFRA / "run_governed.sh").read_text()
    assert "resolve_project_number" in (INFRA / "setup_gateway.sh").read_text()


# ---------------- metadata smoke script ----------------
def _smoke(tmp_path, phase, logs):
    (tmp_path / "gcloud").write_text("#!/bin/bash\ncase \"$*\" in *'auth list'*) echo t@x;; esac\n")
    (tmp_path / "kubectl").write_text(f"""#!/bin/bash
echo "$*" >> {tmp_path}/kubectl.log
case "$*" in
  *"get pod"*) echo '{phase}';;
  *"logs"*) printf '%s' '{logs}';;
esac
""")
    for n in ("gcloud", "kubectl"):
        (tmp_path / n).chmod(0o755)
    env = {**os.environ, "PROJECT_ID": PID, "PROJECT_NUMBER": PNUM, "SMOKE_TIMEOUT_S": "5",
           "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    build = INFRA / ".build"
    existed = build.exists()
    r = subprocess.run(["bash", "check_metadata_auth.sh"], cwd=INFRA, env=env,
                       capture_output=True, text=True)
    if not existed and build.exists() and not any(build.iterdir()):
        build.rmdir()
    return r, (tmp_path / "kubectl.log").read_text()


def test_smoke_pass(tmp_path):
    r, calls = _smoke(tmp_path, "Succeeded", "200")
    assert r.returncode == 0 and r.stdout.strip().splitlines()[-1] == "PASS"
    assert "apply -f" in calls and calls.strip().splitlines()[-1].startswith("delete pod")


def test_smoke_fail_and_cleanup(tmp_path):
    r, calls = _smoke(tmp_path, "Failed", "000")
    assert r.returncode == 1 and r.stdout.strip().splitlines()[-1] == "FAIL"
    assert "connection reset" in r.stderr
    assert calls.strip().splitlines()[-1].startswith("delete pod cost-lab-metadata-smoke")


def test_smoke_never_prints_token_even_if_logged(tmp_path):
    secret = "FAKE-ACCESS-TOKEN-1234-DO-NOT-LOG"
    r, _ = _smoke(tmp_path, "Succeeded", secret)
    assert secret not in r.stdout + r.stderr and "FAKE-ACCESS" not in r.stdout + r.stderr
    assert r.returncode == 1  # not an exact HTTP 200 -> FAIL
