"""Offline tests for SWP frontend mTLS, Workload Identity shared CA, Agent Gateway AuthzPolicy,
runtime-bound-token modes (Path A vs Path B), removal of dead Istio sidecar annotations, and
the optional plain-client SWP connectivity check."""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

INFRA = Path(__file__).resolve().parents[1] / "infra"
spec = importlib.util.spec_from_file_location("swp_check_mtls", INFRA / "swp_check.py")
sc = importlib.util.module_from_spec(spec)
sys.modules["swp_check_mtls"] = sc
spec.loader.exec_module(sc)

PID, PNUM, REG = "active-dahlia-518102-m3", "160827117460", "us-central1"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


def _env(tmp_path, **extra):
    return {**os.environ, "PROJECT_ID": PID, "PROJECT_NUMBER": PNUM, "REGION": REG,
            "COST_LAB_STATE_DIR": str(tmp_path / "state"),
            "COST_LAB_BUILD_DIR": str(tmp_path / "build"),
            "COST_LAB_RESULTS_DIR": str(tmp_path / "results"),
            **{k: str(v) for k, v in extra.items()}}


def _bash(script, tmp_path, **env):
    return subprocess.run(["bash", "-c", "set -euo pipefail; source ./lib.sh; " + script],
                          cwd=INFRA, env=_env(tmp_path, **env), capture_output=True, text=True)


def _render(tmp_path, template, out_name="out.yaml", **env):
    out = tmp_path / out_name
    r = _bash(f"runner_vars; IMAGE=img; render {template} {out}", tmp_path, **env)
    assert r.returncode == 0, r.stderr
    return yaml.safe_load(out.read_text())


# ---------------- 1. Required APIs ----------------
@needs_bash
def test_required_apis_include_agent_gateway_and_ambient_services(tmp_path):
    r = _bash('printf "%s\\n" $REQUIRED_APIS', tmp_path)
    apis = set(r.stdout.split())
    must_have = {
        # newly added Agent Gateway APIs
        "serviceextensions.googleapis.com",
        "iap.googleapis.com",
        "modelarmor.googleapis.com",
        # existing Agent Gateway / Ambient APIs preserved
        "agentregistry.googleapis.com",
        "certificatemanager.googleapis.com",
        "gkehub.googleapis.com",
        "networksecurity.googleapis.com",
        "networkservices.googleapis.com",
        "privateca.googleapis.com",
        "trafficdirector.googleapis.com",
        "telemetry.googleapis.com",
        "aiplatform.googleapis.com",
        "compute.googleapis.com",
        "container.googleapis.com",
    }
    assert must_have <= apis


# ---------------- 2. Workload Identity Pool shared CA ----------------
def test_check_shared_ca_validation():
    assert sc.check_shared_ca({"inlineCertificateIssuanceConfig": {"useDefaultSharedCa": True}}) == []
    probs_false = sc.check_shared_ca({"inlineCertificateIssuanceConfig": {"useDefaultSharedCa": False}})
    assert any("useDefaultSharedCa" in p for p in probs_false)
    probs_missing = sc.check_shared_ca({})
    assert any("inlineCertificateIssuanceConfig is missing" in p for p in probs_missing)


@needs_bash
def test_ensure_wi_pool_shared_ca_idempotent_and_updates_when_missing(tmp_path):
    calls = tmp_path / "gcloud.log"
    state_flag = tmp_path / "shared_ca_on"
    stub = tmp_path / "gcloud"
    stub.write_text(f"""#!/bin/bash
echo "$*" >> {calls}
case "$*" in
  *"workload-identity-pools describe"*)
    if [ -f {state_flag} ]; then
      printf "inlineCertificateIssuanceConfig:\\n  useDefaultSharedCa: true\\n"
    else
      printf "{{}}\\n"
    fi;;
  *"workload-identity-pools update"*"--use-default-shared-ca"*)
    touch {state_flag};;
esac
""")
    stub.chmod(0o755)
    # First call: missing -> runs update -> re-describes -> succeeds
    r1 = _bash("ensure_wi_pool_shared_ca", tmp_path, PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert r1.returncode == 0, r1.stderr
    assert "--use-default-shared-ca" in calls.read_text()
    # Second call: already true -> skips without update
    calls.write_text("")
    r2 = _bash("ensure_wi_pool_shared_ca", tmp_path, PATH=f"{tmp_path}:{os.environ['PATH']}")
    assert r2.returncode == 0 and "already exists, skipping" in r2.stderr
    assert "update" not in calls.read_text()


# ---------------- 3. TrustConfig & ServerTlsPolicy ----------------
@needs_bash
def test_build_trust_config_yaml_deduplicates_pem_anchors(tmp_path):
    pem_a = ("-----BEGIN CERTIFICATE-----\nMIIB+TCCAWICAQAwDQYJKoZIhvcNAQELBQAwEjEQMA4GA1UEAwwH"
             "cm9vdC1hMB4XDTI2MDEwMTAwMDAwMFoXDTM2MDEwMTAwMDAwMFowEjEQMA4GA1UEAwwHcm9vdC1h\n"
             "-----END CERTIFICATE-----\n")
    pem_b = pem_a.replace("cm9vdC1h", "cm9vdC1i")
    f1, f2, out = tmp_path / "a.pem", tmp_path / "b.pem", tmp_path / "tc.yaml"
    f1.write_text(pem_a + "\n" + pem_a)
    f2.write_text(pem_b)
    r = _bash(f"build_trust_config_yaml {f1} {f2} {out}", tmp_path)
    assert r.returncode == 0, r.stderr
    # Never leaks PEM contents to stdout/stderr
    assert "BEGIN CERTIFICATE" not in (r.stdout + r.stderr)
    doc = yaml.safe_load(out.read_text())
    assert len(doc["trustStores"][0]["trustAnchors"]) == 2
    assert sc.check_trust_config(doc, PID, REG, "cost-lab-swp-trust", PNUM) == []


def test_server_tls_policy_manifest_and_validation(tmp_path):
    doc = _render(tmp_path, "manifests/server_tls_policy.yaml")
    assert doc["allowOpen"] is False
    assert doc["mtlsPolicy"]["clientValidationMode"] == "ALLOW_INVALID_OR_MISSING_CLIENT_CERT"
    assert doc["mtlsPolicy"]["clientValidationTrustConfig"] == (
        f"projects/{PNUM}/locations/{REG}/trustConfigs/cost-lab-swp-trust")
    assert sc.check_server_tls_policy(doc, PID, REG, "cost-lab-swp-server-tls",
                                      "cost-lab-swp-trust", PNUM) == []
    # Rejects allowOpen=True or wrong validation mode or wrong trustConfig
    bad_open = {**doc, "allowOpen": True}
    assert any("allowOpen" in p for p in sc.check_server_tls_policy(
        bad_open, PID, REG, "cost-lab-swp-server-tls", "cost-lab-swp-trust", PNUM))
    bad_mode = {**doc, "mtlsPolicy": {**doc["mtlsPolicy"], "clientValidationMode": "REJECT_INVALID"}}
    assert any("ALLOW_INVALID_OR_MISSING_CLIENT_CERT" in p for p in sc.check_server_tls_policy(
        bad_mode, PID, REG, "cost-lab-swp-server-tls", "cost-lab-swp-trust", PNUM))


# ---------------- 4. Secure Web Proxy gateway ----------------
def test_swp_gateway_manifest_and_validation(tmp_path):
    doc = _render(tmp_path, "manifests/swp_gateway.yaml")
    assert doc["ports"] == [443, 80]
    assert doc["routingMode"] == "EXPLICIT_ROUTING_MODE"
    assert doc["certificateUrls"] == [
        f"projects/{PID}/locations/{REG}/certificates/cost-lab-swp-cert"]
    assert doc["serverTlsPolicy"] == (
        f"projects/{PID}/locations/{REG}/serverTlsPolicies/cost-lab-swp-server-tls")
    # Standard subnet, NOT proxy-only subnet
    assert doc["subnetwork"] == f"projects/{PID}/regions/{REG}/subnetworks/cost-lab-subnet"
    assert "proxy-only" not in doc["subnetwork"]
    assert sc.check_swp_gateway(
        doc, PID, REG, "cost-lab-swp", "cost-lab-swp-cert", "cost-lab-swp-server-tls",
        "cost-lab-swp-policy", "cost-lab-subnet", PNUM) == []


@pytest.mark.parametrize("patch,needle", [
    ({"ports": [443]}, "missing required port 80"),
    ({"ports": [80]}, "missing required port 443"),
    ({"certificateUrls": []}, "certificateUrls is missing"),
    ({"serverTlsPolicy": ""}, "serverTlsPolicy is missing"),
    ({"subnetwork": f"projects/{PID}/regions/{REG}/subnetworks/cost-lab-proxy-only"},
     "must use standard subnet"),
    ({"routingMode": "NEXT_HOP_ROUTING_MODE"}, "EXPLICIT_ROUTING_MODE"),
])
def test_swp_gateway_check_rejects_missing_mtls_or_ports_or_wrong_subnet(tmp_path, patch, needle):
    doc = {**_render(tmp_path, "manifests/swp_gateway.yaml"), **patch}
    probs = sc.check_swp_gateway(
        doc, PID, REG, "cost-lab-swp", "cost-lab-swp-cert", "cost-lab-swp-server-tls",
        "cost-lab-swp-policy", "cost-lab-subnet", PNUM)
    assert any(needle in p for p in probs), probs


def test_tls_inspection_and_swp_policy_manifests(tmp_path):
    tip = _render(tmp_path, "manifests/tls_inspection_policy.yaml")
    assert tip["caPool"] == f"projects/{PID}/locations/{REG}/caPools/cost-lab-swp-ca-pool"
    pol = _render(tmp_path, "manifests/swp_policy.yaml")
    assert sc.check_policy(pol, PID, REG, "cost-lab-swp-policy",
                           "cost-lab-swp-tls-inspection", PNUM) == []


def test_tls_inspection_list_verification():
    good = [{
        "name": f"projects/{PID}/locations/{REG}/tlsInspectionPolicies/cost-lab-swp-tls-inspection",
        "caPool": f"projects/{PID}/locations/{REG}/caPools/cost-lab-swp-ca-pool",
    }]
    assert sc.check_tls_inspection_list(
        good, PID, REG, "cost-lab-swp-tls-inspection", "cost-lab-swp-ca-pool", PNUM) == []
    # Project-number canonicalization accepted too
    good_num = [{
        "name": f"projects/{PNUM}/locations/{REG}/tlsInspectionPolicies/cost-lab-swp-tls-inspection",
        "caPool": f"projects/{PNUM}/locations/{REG}/caPools/cost-lab-swp-ca-pool",
    }]
    assert sc.check_tls_inspection_list(
        good_num, PID, REG, "cost-lab-swp-tls-inspection", "cost-lab-swp-ca-pool", PNUM) == []
    # Missing policy fails
    probs_missing = sc.check_tls_inspection_list(
        [], PID, REG, "cost-lab-swp-tls-inspection", "cost-lab-swp-ca-pool", PNUM)
    assert any("not found" in p for p in probs_missing)
    # Wrong CA pool fails
    wrong_pool = [{
        "name": f"projects/{PID}/locations/{REG}/tlsInspectionPolicies/cost-lab-swp-tls-inspection",
        "caPool": f"projects/{PID}/locations/{REG}/caPools/other-pool",
    }]
    probs_pool = sc.check_tls_inspection_list(
        wrong_pool, PID, REG, "cost-lab-swp-tls-inspection", "cost-lab-swp-ca-pool", PNUM)
    assert any("caPool" in p for p in probs_pool)


@pytest.mark.parametrize("routing_mode,should_pass", [
    ("EXPLICIT_ROUTING_MODE", True),
    (None, True),
    ("", True),
    ("NEXT_HOP_ROUTING_MODE", False),
])
def test_swp_gateway_routing_mode_default_handling(tmp_path, routing_mode, should_pass):
    doc = _render(tmp_path, "manifests/swp_gateway.yaml")
    if routing_mode is None:
        doc.pop("routingMode", None)
    else:
        doc["routingMode"] = routing_mode
    probs = sc.check_swp_gateway(
        doc, PID, REG, "cost-lab-swp", "cost-lab-swp-cert", "cost-lab-swp-server-tls",
        "cost-lab-swp-policy", "cost-lab-subnet", PNUM)
    if should_pass:
        assert probs == [], probs
    else:
        assert any("EXPLICIT_ROUTING_MODE" in p for p in probs), probs


def test_no_script_uses_tls_inspection_describe():
    for f in INFRA.glob("*.sh"):
        text = f.read_text()
        assert "tls-inspection-policies describe" not in text, f"{f.name} uses unsupported describe"


def test_verify_warns_not_fails_on_stale_live_istio_annotation():
    v = (INFRA / "verify_gateway.sh").read_text()
    assert 'warn "live Deployment $RUNNER_NAME is stale' in v
    assert 'fail "dead Istio sidecar annotation $ISTIO_SIDECAR_EXCL_ANN found in rendered' in v


# ---------------- 5 & 6. Agent Gateway AuthzPolicy & runtime-bound-token modes ----------------
@pytest.mark.parametrize("bound_flag,expected_sni", [
    ("false", "us-central1-aiplatform.googleapis.com"),
    ("true", "us-central1-aiplatform.mtls.googleapis.com"),
])
def test_authz_policy_and_runner_stay_in_sync_across_bound_token_modes(
    tmp_path, bound_flag, expected_sni
):
    ap = _render(tmp_path, "manifests/agent_gateway_authz_policy.yaml", "ap.yaml",
                 COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=bound_flag)
    assert ap["target"]["resources"] == [
        f"projects/{PID}/locations/{REG}/agentGateways/cost-governance-gateway"]
    assert ap["action"] == "ALLOW"
    assert ap["policyProfile"] == "REQUEST_AUTHZ"
    assert "loadBalancingScheme" not in ap["target"]
    assert sc.check_authz_policy(
        ap, PID, REG, "cost-lab-allow-vertex", "cost-governance-gateway", expected_sni, PNUM) == []

    runner = _render(tmp_path, "manifests/runner_deployment.yaml", "runner.yaml",
                     COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN=bound_flag)
    env = {e["name"]: e["value"] for e in runner["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["GOOGLE_API_ENABLE_RUNTIME_BOUND_TOKEN"] == bound_flag


def test_authz_policy_rejects_wrong_target_or_sni(tmp_path):
    ap = _render(tmp_path, "manifests/agent_gateway_authz_policy.yaml")
    # Targeting SWP gateway instead of agentGateway must fail
    wrong_target = {**ap, "target": {"resources": [
        f"projects/{PID}/locations/{REG}/gateways/cost-lab-swp"]}}
    assert any("target.resources" in p for p in sc.check_authz_policy(
        wrong_target, PID, REG, "cost-lab-allow-vertex", "cost-governance-gateway",
        "us-central1-aiplatform.googleapis.com", PNUM))
    # Wrong SNI must fail
    assert any("SNIs" in p for p in sc.check_authz_policy(
        ap, PID, REG, "cost-lab-allow-vertex", "cost-governance-gateway",
        "us-central1-aiplatform.mtls.googleapis.com", PNUM))


@needs_bash
def test_invalid_bound_token_flag_rejected(tmp_path):
    r = _bash("validate_runtime_bound_token_mode", tmp_path,
              COST_LAB_ENABLE_RUNTIME_BOUND_TOKEN="maybe")
    assert r.returncode != 0 and "true or false" in r.stderr


# ---------------- 7. Dead Istio annotation check ----------------
@needs_bash
def test_check_annotations_and_runner_reject_dead_istio_annotation(tmp_path):
    out = tmp_path / "runner.yaml"
    _bash(f"runner_vars; IMAGE=img; render manifests/runner_deployment.yaml {out}", tmp_path,
          COST_LAB_IDENTITY_MODE="agent")
    doc = yaml.safe_load(out.read_text())
    doc["spec"]["template"]["metadata"]["annotations"][
        "traffic.sidecar.istio.io/excludeOutboundIPRanges"] = "169.254.169.254/32"
    out.write_text(yaml.safe_dump(doc))
    r1 = _bash(f"check_agent_identity_annotations {out} pod_template", tmp_path,
               COST_LAB_IDENTITY_MODE="agent")
    r2 = _bash(f"check_runner_deployment {out}", tmp_path, COST_LAB_IDENTITY_MODE="agent")
    assert "dead Istio sidecar annotation" in r1.stdout
    assert "dead Istio sidecar annotation" in r2.stdout


# ---------------- 8. Optional SWP live connectivity check ----------------
@needs_bash
@pytest.mark.parametrize("curl_out,expect_rc,needle", [
    ("http=404 ssl_verify=0", 0, "PASS"),
    ("http=401 ssl_verify=0", 0, "PASS"),
    ("curl: (56) Recv failure: Connection reset by peer http=000 ssl_verify=0", 1, "FAIL"),
    ("http=200 ssl_verify=19", 1, "TLS verification"),
])
def test_check_swp_connectivity_outcomes_and_cleanup(tmp_path, curl_out, expect_rc, needle):
    (tmp_path / "gcloud").write_text("#!/bin/bash\ncase \"$*\" in *'auth list'*) echo t@x;; esac\n")
    (tmp_path / "kubectl").write_text(f"""#!/bin/bash
echo "$*" >> {tmp_path}/kubectl.log
case "$*" in
  *"rollout status"*) exit 0;;
  *"get pods"*) echo cost-lab-plain-client-xyz;;
  *"exec "*" curl "*) printf '%s' '{curl_out}';;
esac
""")
    for n in ("gcloud", "kubectl"):
        (tmp_path / n).chmod(0o755)
    r = subprocess.run(["bash", "check_swp_connectivity.sh"], cwd=INFRA,
                       env=_env(tmp_path, PATH=f"{tmp_path}:{os.environ['PATH']}"),
                       capture_output=True, text=True)
    assert r.returncode == expect_rc
    assert needle in (r.stdout + r.stderr)
    calls = (tmp_path / "kubectl.log").read_text().strip().splitlines()
    assert calls[-1].startswith("delete deployment cost-lab-plain-client")


# ---------------- 9. Agent Identity IAM principal syntax ----------------
@needs_bash
def test_agent_identity_principal_matches_documented_format(tmp_path):
    r = _bash("agent_identity_principal", tmp_path)
    assert r.returncode == 0
    assert r.stdout.strip() == (
        f"principal://agents.global.proj-{PNUM}.system.id.goog/resources/container/"
        f"projects/{PNUM}/locations/{REG}/clusters/cost-lab-cluster/ns/cost-lab/sa/cost-lab-agent"
    )
