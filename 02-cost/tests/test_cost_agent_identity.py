"""Agent Identity Deployment runtime: rendering, verification and the Deployment-based smoke check.
All file side effects go to tmp dirs via COST_LAB_STATE_DIR / COST_LAB_BUILD_DIR."""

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


def _env(tmp_path, **extra):
    return {**os.environ, "PROJECT_ID": PID, "PROJECT_NUMBER": PNUM,
            "COST_LAB_STATE_DIR": str(tmp_path / "state"),
            "COST_LAB_BUILD_DIR": str(tmp_path / "build"),
            "COST_LAB_RESULTS_DIR": str(tmp_path / "results"),
            **{k: str(v) for k, v in extra.items()}}


def _bash(script, tmp_path, **env):
    return subprocess.run(["bash", "-c", "source ./lib.sh; " + script], cwd=INFRA,
                          env=_env(tmp_path, **env), capture_output=True, text=True)


def _render(tmp_path, template, out="m.yaml", **env):
    r = _bash(f"runner_vars; IMAGE=img; render {template} {tmp_path}/{out}", tmp_path, **env)
    assert r.returncode == 0, r.stderr
    return tmp_path / out


# ---------------- runner Deployment rendering ----------------
def test_runner_deployment_rendering(tmp_path):
    d = yaml.safe_load(_render(tmp_path, "manifests/runner_deployment.yaml",
                               COST_LAB_ENFORCEMENT_MODE="lab").read_text())
    assert d["kind"] == "Deployment" and d["metadata"]["name"] == "cost-lab-runner"
    assert d["metadata"]["namespace"] == "cost-lab" and d["spec"]["replicas"] == 1
    assert d["metadata"]["labels"]["registry.gke.io/functional-type"] == "AGENT"
    pod = d["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "cost-lab-agent"
    c = pod["containers"][0]
    assert c["command"] == ["sleep", "infinity"], "must not run the benchmark on startup"
    assert c["image"] == "img"
    env = {e["name"]: e["value"] for e in c["env"]}
    assert env["COST_LAB_GATEWAY_MODE"] == "regional_endpoint"
    assert env["COST_LAB_ENFORCEMENT_MODE"] == "lab"
    assert not any("KEY" in k for k in env)


def test_runner_agent_identity_annotations(tmp_path):
    d = yaml.safe_load(_render(tmp_path, "manifests/runner_deployment.yaml").read_text())
    ann = d["spec"]["template"]["metadata"]["annotations"]
    assert ann["iam.gke.io/spiffe-identity-type"] == "agent-identity"
    assert ann["iam.gke.io/identity"] == IDENT
    assert ann["iam.gke.io/inject-podcertificates"] == "true"
    assert "annotations" not in d["metadata"] or "iam.gke.io/identity" not in d["metadata"]["annotations"]


def test_no_job_manifests_remain():
    assert not (INFRA / "cost_lab_job.yaml").exists()
    assert not (INFRA / "manifests/metadata_smoke_pod.yaml").exists()
    for f in INFRA.glob("**/*.yaml"):
        if ".build" in f.parts:
            continue
        assert "kind: Job" not in f.read_text(), f"{f} still defines a Job"


def test_project_number_is_not_hard_coded():
    for f in ("manifests/runner_deployment.yaml", "manifests/metadata_smoke_deployment.yaml"):
        text = (INFRA / f).read_text()
        assert PNUM not in text and "proj-${PROJECT_NUMBER}" in text


# ---------------- verification helpers ----------------
def test_check_runner_deployment_ok_and_failures(tmp_path):
    f = _render(tmp_path, "manifests/runner_deployment.yaml")
    assert _bash(f"check_runner_deployment {f}", tmp_path).stdout.strip() == ""
    t = f.read_text()
    f.write_text(t.replace('registry.gke.io/functional-type: "AGENT"', 'x: "y"')
                 .replace("serviceAccountName: cost-lab-agent", "serviceAccountName: default")
                 .replace('["sleep", "infinity"]', '["python", "-m", "cost_lab"]'))
    out = _bash(f"check_runner_deployment {f}", tmp_path).stdout
    assert "registry.gke.io/functional-type" in out and "serviceAccountName" in out
    assert "sleep infinity" in out


def test_check_annotations_detects_missing(tmp_path):
    f = _render(tmp_path, "manifests/runner_deployment.yaml")
    assert _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path).stdout.strip() == ""
    f.write_text(f.read_text().replace('iam.gke.io/inject-podcertificates: "true"\n', ""))
    out = _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path).stdout
    assert "inject-podcertificates" in out


@pytest.mark.parametrize("num", ["", "active-dahlia", "12a3"])
def test_resolve_project_number_rejects_non_numeric(tmp_path, num):
    stub = tmp_path / "gcloud"
    stub.write_text(f"#!/bin/bash\necho '{num}'\n")
    stub.chmod(0o755)
    env = _env(tmp_path, PATH=f"{tmp_path}:{os.environ['PATH']}")
    env.pop("PROJECT_NUMBER")
    r = subprocess.run(["bash", "-c", "source ./lib.sh; resolve_project_number"], cwd=INFRA,
                       env=env, capture_output=True, text=True)
    assert r.returncode != 0 and "project number" in r.stderr


def test_verify_wires_deployment_checks():
    v = (INFRA / "verify_gateway.sh").read_text()
    assert 'check_runner_deployment "$dep"' in v
    assert 'check_agent_identity_annotations "$dep" pod_template' in v
    assert "Agent Registry label" in v and "--dry-run=server" in v and "availableReplicas" in v
    assert "check_metadata_auth.sh" in v
    assert "job-verify" not in v and "Job " not in v


# ---------------- Agent Identity runtime check (smoke Deployment) ----------------
MNT = "/var/run/secrets/workload-spiffe-credentials"
SPIFFE = "kube-api-access-x gke-workload-spiffe-credentials"
FILES = f"{MNT}/certificates.pem\n{MNT}/private_key.pem\n{MNT}/ca_certificates.pem"
HAVE_OPENSSL = shutil.which("openssl") is not None


def _cert(tmp_path, trust_domain):
    """Self-signed PUBLIC test cert with a SPIFFE URI SAN (key stays in tmp, never 'exec cat'-ed)."""
    c = tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(tmp_path / "testkey.pem"), "-out", str(c), "-days", "1",
                    "-subj", "/CN=t", "-addext",
                    f"subjectAltName=URI:spiffe://{trust_domain}/ns/cost-lab/sa/cost-lab-agent"],
                   check=True, capture_output=True)
    return c


def _smoke(tmp_path, volumes=SPIFFE, http="000", ready=True, ident=IDENT, files=FILES,
           cert=None, inject="true", mnt=MNT):
    cert = cert or (_cert(tmp_path, f"agents.global.proj-{PNUM}.system.id.goog")
                    if HAVE_OPENSSL else None)
    cert_cmd = f"cat {cert}" if cert else "true"
    (tmp_path / "gcloud").write_text("#!/bin/bash\ncase \"$*\" in *'auth list'*) echo t@x;; esac\n")
    (tmp_path / "kubectl").write_text(f"""#!/bin/bash
echo "$*" >> {tmp_path}/kubectl.log
case "$*" in
  *"rollout status"*) {'exit 0' if ready else 'exit 1'};;
  *"get pods"*) echo cost-lab-metadata-smoke-abc;;
  *"spec.volumes"*) echo '{volumes}';;
  *"spiffe-identity-type"*) echo agent-identity;;
  *"iam\\.gke\\.io/identity"*) echo '{ident}';;
  *"inject-podcertificates"*) echo '{inject}';;
  *"volumeMounts"*) echo '{mnt}';;
  *"exec "*"find "*) printf '{files}\\n';;
  *"exec "*" cat "*"certificates.pem"*) {cert_cmd};;
  *"exec "*"curl"*) printf '%s' '{http}';;
esac
""")
    for n in ("gcloud", "kubectl"):
        (tmp_path / n).chmod(0o755)
    r = subprocess.run(["bash", "check_metadata_auth.sh"], cwd=INFRA,
                       env=_env(tmp_path, PATH=f"{tmp_path}:{os.environ['PATH']}"),
                       capture_output=True, text=True)
    return r, (tmp_path / "kubectl.log").read_text()


def _last_is_cleanup(calls):
    return calls.strip().splitlines()[-1].startswith("delete deployment cost-lab-metadata-smoke")


def test_pass_even_when_metadata_token_fails(tmp_path):
    r, calls = _smoke(tmp_path, http="000")
    assert r.returncode == 0 and r.stdout.strip().splitlines()[-1] == "PASS", r.stderr
    assert "diagnostic only" in r.stderr and "NOT" in r.stderr
    assert "gke-workload-spiffe-credentials present" in r.stderr
    assert "certificate material present: certificates.pem" in r.stderr
    assert _last_is_cleanup(calls)


def test_pass_with_metadata_200_reports_diagnostic(tmp_path):
    r, _ = _smoke(tmp_path, http="200")
    assert r.returncode == 0 and "diagnostic: direct metadata token request returned HTTP 200" in r.stderr


@pytest.mark.skipif(not HAVE_OPENSSL, reason="openssl required")
def test_san_trust_domain_checked(tmp_path):
    r, _ = _smoke(tmp_path)
    assert f"SAN contains SPIFFE trust domain spiffe://agents.global.proj-{PNUM}.system.id.goog" in r.stderr
    wrong = _cert(tmp_path, "agents.global.proj-999.system.id.goog")
    r2, calls2 = _smoke(tmp_path, cert=wrong)
    assert r2.returncode == 1 and "SAN does not contain" in r2.stderr and _last_is_cleanup(calls2)


@pytest.mark.parametrize("kw,needle", [
    ({"volumes": "kube-api-access-x"}, "gke-workload-spiffe-credentials missing"),
    ({"ident": "spiffe://agents.global.proj-1.system.id.goog/*"}, "iam.gke.io/identity="),
    ({"inject": "false"}, "inject-podcertificates='false'"),
    ({"files": f"{MNT}/ca_certificates.pem"}, "no non-empty private-key file"),
    ({"files": f"{MNT}/private_key.pem"}, "no non-empty certificate file"),
    ({"mnt": ""}, "not mounted"),
    ({"ready": False}, "did not become Ready"),
])
def test_hard_failures(tmp_path, kw, needle):
    r, calls = _smoke(tmp_path, **kw)
    assert r.returncode == 1 and r.stdout.strip().splitlines()[-1] == "FAIL"
    assert needle in r.stderr, r.stderr
    assert _last_is_cleanup(calls)


def test_private_key_never_read_and_token_never_printed(tmp_path):
    secret = "FAKE-ACCESS-TOKEN-1234-DO-NOT-LOG"
    r, calls = _smoke(tmp_path, http=secret)
    out = r.stdout + r.stderr
    assert "FAKE-ACCESS" not in out
    assert "PRIVATE KEY" not in out and "BEGIN" not in out
    cats = [l for l in calls.splitlines() if " cat " in l]
    assert all("private_key" not in l and "key.pem" not in l for l in cats)
    assert r.returncode == 0  # metadata result is diagnostic only
