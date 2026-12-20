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
    # Default mode (workload): NO experimental iam.gke.io Agent Identity annotations
    d_wl = yaml.safe_load(_render(tmp_path, "manifests/runner_deployment.yaml", "workload.yaml").read_text())
    ann_wl = (d_wl["spec"]["template"]["metadata"].get("annotations") or {})
    assert "iam.gke.io/spiffe-identity-type" not in ann_wl
    assert "iam.gke.io/identity" not in ann_wl
    assert "iam.gke.io/inject-podcertificates" not in ann_wl

    # Opt-in agent mode, Path B (unbound-token): spiffe + identity, NO inject-podcertificates
    d = yaml.safe_load(_render(tmp_path, "manifests/runner_deployment.yaml", "agent_b.yaml",
                               COST_LAB_IDENTITY_MODE="agent").read_text())
    ann = d["spec"]["template"]["metadata"]["annotations"]
    assert ann["iam.gke.io/spiffe-identity-type"] == "agent-identity"
    assert ann["iam.gke.io/identity"] == IDENT
    assert "iam.gke.io/inject-podcertificates" not in ann
    assert "annotations" not in d["metadata"] or "iam.gke.io/identity" not in d["metadata"]["annotations"]

    # Opt-in agent mode, Path A (bound-token): inject-podcertificates enabled
    d_bound = yaml.safe_load(_render(tmp_path, "manifests/runner_deployment.yaml", "bound.yaml",
                                     COST_LAB_IDENTITY_MODE="agent",
                                     COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN="true").read_text())
    ann_b = d_bound["spec"]["template"]["metadata"]["annotations"]
    assert ann_b["iam.gke.io/spiffe-identity-type"] == "agent-identity"
    assert ann_b["iam.gke.io/identity"] == IDENT
    assert ann_b["iam.gke.io/inject-podcertificates"] == "true"


def test_agent_identity_mode_warns_and_invalid_rejected(tmp_path):
    r_warn = _bash("agent_identity_mode_banner", tmp_path, COST_LAB_IDENTITY_MODE="agent")
    assert r_warn.returncode == 0 and "unsupported in the preview environment" in r_warn.stderr
    r_bad = _bash("validate_identity_mode", tmp_path, COST_LAB_IDENTITY_MODE="bogus")
    assert r_bad.returncode != 0 and "workload or agent" in r_bad.stderr


def test_no_job_manifests_remain():
    assert not (INFRA / "cost_lab_job.yaml").exists()
    assert not (INFRA / "manifests/metadata_smoke_pod.yaml").exists()
    for f in INFRA.glob("**/*.yaml"):
        if ".build" in f.parts:
            continue
        assert "kind: Job" not in f.read_text(), f"{f} still defines a Job"


def test_project_number_is_not_hard_coded():
    for f in ("manifests/runner_deployment.yaml", "manifests/metadata_smoke_deployment.yaml", "lib.sh"):
        text = (INFRA / f).read_text()
        assert PNUM not in text
    assert "proj-${PROJECT_NUMBER}" in (INFRA / "manifests/metadata_smoke_deployment.yaml").read_text()
    assert "proj-${PROJECT_NUMBER}" in (INFRA / "lib.sh").read_text()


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
    # Experimental agent mode, Path B rejects inject-podcertificates when present
    f_b = _render(tmp_path, "manifests/runner_deployment.yaml", "path_b.yaml",
                  COST_LAB_IDENTITY_MODE="agent")
    assert _bash(f"check_agent_identity_annotations {f_b} pod_template", tmp_path,
                 COST_LAB_IDENTITY_MODE="agent").stdout.strip() == ""
    doc_b = yaml.safe_load(f_b.read_text())
    doc_b["spec"]["template"]["metadata"]["annotations"]["iam.gke.io/inject-podcertificates"] = "true"
    f_b.write_text(yaml.safe_dump(doc_b))
    out_b = _bash(f"check_agent_identity_annotations {f_b} pod_template", tmp_path,
                  COST_LAB_IDENTITY_MODE="agent").stdout
    assert "must be omitted" in out_b

    # Experimental agent mode, Path A requires inject-podcertificates
    f = _render(tmp_path, "manifests/runner_deployment.yaml", "path_a.yaml",
                COST_LAB_IDENTITY_MODE="agent",
                COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN="true")
    assert _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path,
                 COST_LAB_IDENTITY_MODE="agent",
                 COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN="true").stdout.strip() == ""
    doc = yaml.safe_load(f.read_text())
    del doc["spec"]["template"]["metadata"]["annotations"]["iam.gke.io/inject-podcertificates"]
    f.write_text(yaml.safe_dump(doc))
    out = _bash(f"check_agent_identity_annotations {f} pod_template", tmp_path,
                COST_LAB_IDENTITY_MODE="agent",
                COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN="true").stdout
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
TD = f"agents.global.proj-{PNUM}.system.id.goog"
BUNDLE = "x509.credential-bundle.private-key.pem"
TRUST = f"{TD}.spiffe-trust-bundle.pem"
HAVE_OPENSSL = shutil.which("openssl") is not None
needs_openssl = pytest.mark.skipif(not HAVE_OPENSSL, reason="openssl required")


def _bundle(tmp_path, trust_domain=TD, name="bundle.pem"):
    """Combined credential bundle like GKE Agent Identity: cert chain THEN private key."""
    c, k = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(k),
                    "-out", str(c), "-days", "1", "-subj", "/CN=t", "-addext",
                    f"subjectAltName=URI:spiffe://{trust_domain}/ns/cost-lab/sa/cost-lab-agent"],
                   check=True, capture_output=True)
    b = tmp_path / name
    b.write_text(c.read_text() + k.read_text())
    c.unlink(); k.unlink()
    return b


def _smoke(tmp_path, volumes=SPIFFE, http="000", ready=True, ident=IDENT, inject="true",
           mnt=MNT, bundle_state="present", trust_state="present", pod_openssl=False,
           bundle_file=None):
    bundle_file = bundle_file or (_bundle(tmp_path) if HAVE_OPENSSL else tmp_path / "none")
    (tmp_path / "gcloud").write_text("#!/bin/bash\ncase \"$*\" in *'auth list'*) echo t@x;; esac\n")
    (tmp_path / "kubectl").write_text(f"""#!/bin/bash
echo "$*" >> {tmp_path}/kubectl.log
state() {{ case "$1" in *{BUNDLE}) echo {bundle_state};; *{TRUST}) echo {trust_state};; *) echo missing;; esac; }}
case "$*" in
  *"rollout status"*) {'exit 0' if ready else 'exit 1'};;
  *"get pods"*) echo cost-lab-metadata-smoke-abc;;
  *"spec.volumes"*) echo '{volumes}';;
  *"spiffe-identity-type"*) echo agent-identity;;
  *"iam\\.gke\\.io/identity"*) echo '{ident}';;
  *"inject-podcertificates"*) echo '{inject}';;
  *"volumeMounts"*) echo '{mnt}';;
  *"exec "*" ls -1 "*)
    [ "{bundle_state}" != missing ] && echo {BUNDLE}; [ "{trust_state}" != missing ] && echo {TRUST}; exit 0;;
  *"exec "*" test -e "*) [ "$(state "${{@: -1}}")" != missing ];;
  *"exec "*" test -s "*) [ "$(state "${{@: -1}}")" = present ];;
  *"exec "*"command -v openssl"*) {'exit 0' if pod_openssl else 'exit 1'};;
  *"exec "*" openssl x509 -in "*) openssl x509 -in {bundle_file} -noout -ext subjectAltName;;
  *"exec "*" awk "*)
    while [ "$1" != awk ]; do shift; done; shift; awk "$1" {bundle_file};;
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


@needs_openssl
def test_pass_with_bundles_and_metadata_000_is_diagnostic(tmp_path):
    r, calls = _smoke(tmp_path, http="000")
    assert r.returncode == 0 and r.stdout.strip().splitlines()[-1] == "PASS", r.stderr
    assert f"credential bundle present and non-empty: {BUNDLE}" in r.stderr
    assert f"trust bundle present and non-empty: {TRUST}" in r.stderr
    assert f"URI:spiffe://{TD}/" in r.stderr
    assert "diagnostic only" in r.stderr
    assert f"ls -1 {MNT}" in calls and f"    {BUNDLE}" in r.stderr   # names-only listing
    assert _last_is_cleanup(calls)


@needs_openssl
def test_pass_with_in_pod_openssl(tmp_path):
    r, calls = _smoke(tmp_path, pod_openssl=True, http="200")
    assert r.returncode == 0 and "(in-Pod openssl)" in r.stderr
    assert f"openssl x509 -in {MNT}/{BUNDLE} -noout -ext subjectAltName" in calls
    assert "awk" not in calls


@needs_openssl
def test_no_separate_cert_or_key_files_required(tmp_path):
    r, _ = _smoke(tmp_path)
    assert r.returncode == 0
    assert "certificate file" not in r.stderr and "private-key file" not in r.stderr


@needs_openssl
@pytest.mark.parametrize("kw,needle", [
    ({"bundle_state": "missing"}, f"credential bundle {MNT}/{BUNDLE} missing"),
    ({"bundle_state": "empty"}, f"credential bundle {MNT}/{BUNDLE} is empty"),
    ({"trust_state": "missing"}, f"trust bundle {MNT}/{TRUST} missing"),
    ({"trust_state": "empty"}, f"trust bundle {MNT}/{TRUST} is empty"),
    ({"volumes": "kube-api-access-x"}, "gke-workload-spiffe-credentials missing"),
    ({"ident": "spiffe://agents.global.proj-1.system.id.goog/*"}, "iam.gke.io/identity="),
    ({"inject": "false"}, "inject-podcertificates='false'"),
    ({"mnt": ""}, "not mounted"),
    ({"ready": False}, "did not become Ready"),
])
def test_hard_failures(tmp_path, kw, needle):
    r, calls = _smoke(tmp_path, **kw)
    assert r.returncode == 1 and r.stdout.strip().splitlines()[-1] == "FAIL"
    assert needle in r.stderr, r.stderr
    assert _last_is_cleanup(calls)


@needs_openssl
@pytest.mark.parametrize("pod_openssl", [False, True])
def test_wrong_spiffe_san_fails(tmp_path, pod_openssl):
    wrong = _bundle(tmp_path, "agents.global.proj-999.system.id.goog", "wrong.pem")
    r, calls = _smoke(tmp_path, bundle_file=wrong, pod_openssl=pod_openssl)
    assert r.returncode == 1 and "SAN does not contain" in r.stderr and _last_is_cleanup(calls)


@needs_openssl
def test_private_key_never_printed_or_copied_out(tmp_path):
    secret = "FAKE-ACCESS-TOKEN-1234-DO-NOT-LOG"
    r, calls = _smoke(tmp_path, http=secret)
    out = r.stdout + r.stderr
    assert r.returncode == 0  # metadata result is diagnostic only
    assert "FAKE-ACCESS" not in out and "PRIVATE KEY" not in out and "BEGIN" not in out
    assert " cat " not in calls, "no file is ever cat-ed"


@needs_openssl
def test_awk_extraction_never_emits_private_key(tmp_path):
    """The in-Pod awk used when the Pod lacks openssl must output only the first cert block."""
    import re

    script = (INFRA / "check_metadata_auth.sh").read_text()
    prog = re.search(r"awk \\\n\s*'([^']+)'", script).group(1)
    b = _bundle(tmp_path)
    out = subprocess.run(["awk", prog, str(b)], capture_output=True, text=True).stdout
    assert out.startswith("-----BEGIN CERTIFICATE-----") and out.rstrip().endswith("-----END CERTIFICATE-----")
    assert "PRIVATE KEY" not in out
