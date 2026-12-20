"""SWP verification against the ACTUAL gcloud surface: gateway-security-policies (and rules)
support only import/export/list/delete — no describe."""

import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra"
spec = importlib.util.spec_from_file_location("swp_check", INFRA / "swp_check.py")
sc = importlib.util.module_from_spec(spec)
sys.modules["swp_check"] = sc
spec.loader.exec_module(sc)

P, R = "demo", "us-central1"
POLICY_YAML = (f"name: projects/{P}/locations/{R}/gatewaySecurityPolicies/cost-lab-swp-policy\n"
               f"tlsInspectionPolicy: projects/{P}/locations/{R}/tlsInspectionPolicies/"
               "cost-lab-swp-tls-inspection\n")
RULE_YAML = (f"name: projects/{P}/locations/{R}/gatewaySecurityPolicies/cost-lab-swp-policy"
             "/rules/allow-gemini\nbasicProfile: ALLOW\nenabled: true\npriority: 100\n"
             f"sessionMatcher: \"host() == '{R}-aiplatform.googleapis.com'\"\n")


# ---------------- pure checks ----------------
@pytest.mark.parametrize("uri", [
    f"//networkservices.googleapis.com/projects/{P}/locations/{R}/gateways/cost-lab-swp",
    f"projects/{P}/locations/{R}/gateways/cost-lab-swp",
    f"https://networkservices.googleapis.com/v1/projects/{P}/locations/{R}/gateways/cost-lab-swp",
    f'"//networkservices.googleapis.com/projects/{P}/locations/{R}/gateways/cost-lab-swp"',
])
def test_normalize_accepts_canonical_and_short_forms(uri):
    assert sc.normalize(uri) == f"projects/{P}/locations/{R}/gateways/cost-lab-swp"


def test_gateway_ref_canonical_uri_accepted():
    doc = {"selfManaged": {"resourceUris": [
        f"//networkservices.googleapis.com/projects/{P}/locations/{R}/gateways/cost-lab-swp"]}}
    assert sc.check_gateway_ref(doc, P, R, "cost-lab-swp") == []
    assert sc.check_gateway_ref(doc, P, R, "other-swp")
    assert sc.check_gateway_ref({"googleManaged": {}}, P, R, "cost-lab-swp") == \
        ["Agent Gateway is not selfManaged"]


def test_policy_checks():
    import yaml

    assert sc.check_policy(yaml.safe_load(POLICY_YAML), P, R, "cost-lab-swp-policy") == []
    wrong = {"name": f"projects/{P}/locations/europe-west4/gatewaySecurityPolicies/cost-lab-swp-policy"}
    probs = sc.check_policy(wrong, P, R, "cost-lab-swp-policy")
    assert any("location" in p for p in probs) and any("expected" in p for p in probs)
    assert sc.check_policy({}, P, R, "x") == []  # name omitted: export success == exists


def test_rule_checks_pass():
    import yaml

    assert sc.check_rule(yaml.safe_load(RULE_YAML), P, R, "cost-lab-swp-policy", "allow-gemini") == []


@pytest.mark.parametrize("change,needle", [
    (("basicProfile: ALLOW", "basicProfile: DENY"), "basicProfile"),
    (("enabled: true", "enabled: false"), "enabled"),
    (("us-central1-aiplatform", "aiplatform"), "sessionMatcher"),
    (("us-central1-aiplatform", "europe-west4-aiplatform"), "sessionMatcher"),
])
def test_rule_checks_fail(change, needle):
    import yaml

    doc = yaml.safe_load(RULE_YAML.replace(*change))
    probs = sc.check_rule(doc, P, R, "cost-lab-swp-policy", "allow-gemini")
    assert any(needle in p for p in probs)


def test_cli_exit_codes(tmp_path):
    good = tmp_path / "r.yaml"; good.write_text(RULE_YAML)
    bad = tmp_path / "b.yaml"; bad.write_text(RULE_YAML.replace("ALLOW", "DENY"))
    args = ["--project", P, "--region", R, "--policy", "cost-lab-swp-policy", "--name", "allow-gemini"]
    assert sc.main(["rule", str(good), *args]) == 0
    assert sc.main(["rule", str(bad), *args]) == 1


# ---------------- shell, with a gcloud stub matching the real CLI surface ----------------
STUB = r"""#!/bin/bash
echo "$*" >> "$STUB_DIR/calls.log"
args="$*"
dest=""; for a in "$@"; do case "$a" in --destination=*) dest="${a#--destination=}";; esac; done
case "$args" in
  *"gateway-security-policies rules describe"*|*"gateway-security-policies describe"*)
    echo "ERROR: (gcloud.network-security.gateway-security-policies) Invalid choice: 'describe'." >&2
    exit 2;;
  *"gateway-security-policies rules export allow-gemini"*)
    [ -f "$STUB_DIR/rule.yaml" ] || { echo "NOT_FOUND" >&2; exit 1; }
    cp "$STUB_DIR/rule.yaml" "$dest";;
  *"gateway-security-policies export"*)
    [ -f "$STUB_DIR/policy.yaml" ] || { echo "NOT_FOUND" >&2; exit 1; }
    cp "$STUB_DIR/policy.yaml" "$dest";;
  *"gateway-security-policies list"*)
    [ -f "$STUB_DIR/policy.yaml" ] && echo "projects/demo/locations/us-central1/gatewaySecurityPolicies/cost-lab-swp-policy";
    exit 0;;
  *) exit 0;;
esac
"""

needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="bash required")


@pytest.fixture
def stub(tmp_path):
    (tmp_path / "gcloud").write_text(STUB)
    (tmp_path / "gcloud").chmod(0o755)
    return tmp_path


def _bash(script, d):
    env = {**os.environ, "PROJECT_ID": P, "REGION": R, "STUB_DIR": str(d),
           "PATH": f"{d}:{os.environ['PATH']}"}
    return subprocess.run(["bash", "-c", f"source ./lib.sh; BUILD_DIR={d}/build; {script}"],
                          cwd=INFRA, env=env, capture_output=True, text=True)


@needs_bash
def test_policy_exists_via_list_exact_name(stub):
    assert "MISSING" in _bash("swp_policy_exists && echo EXISTS || echo MISSING", stub).stdout
    (stub / "policy.yaml").write_text(POLICY_YAML)
    assert "EXISTS" in _bash("swp_policy_exists && echo EXISTS || echo MISSING", stub).stdout
    r = _bash("SWP_POLICY_NAME=cost-lab-swp; swp_policy_exists && echo EXISTS || echo MISSING", stub)
    assert "MISSING" in r.stdout, "must be exact-name, not prefix, matching"


@needs_bash
def test_export_helpers_use_supported_commands(stub):
    (stub / "policy.yaml").write_text(POLICY_YAML)
    (stub / "rule.yaml").write_text(RULE_YAML)
    r = _bash(f"swp_policy_export {stub}/p.yaml && swp_rule_export allow-gemini {stub}/r.yaml "
              "&& echo OK", stub)
    assert "OK" in r.stdout, r.stderr
    calls = (stub / "calls.log").read_text()
    assert "gateway-security-policies export cost-lab-swp-policy --location=us-central1" in calls
    assert ("gateway-security-policies rules export allow-gemini "
            "--gateway-security-policy=cost-lab-swp-policy --location=us-central1 "
            "--project=demo --destination=") in calls
    assert "describe" not in calls


@needs_bash
def test_gateway_backed_by_swp_canonical(stub):
    f = stub / "gw.json"
    f.write_text('{"selfManaged": {"resourceUris": ["//networkservices.googleapis.com/projects/'
                 'demo/locations/us-central1/gateways/cost-lab-swp"]}}')
    assert _bash(f"gateway_backed_by_swp {f}", stub).returncode == 0
    f.write_text('{"googleManaged": {"governedAccessPath": "AGENT_TO_ANYWHERE"}}')
    assert _bash(f"gateway_backed_by_swp {f}", stub).returncode != 0


def test_no_script_uses_unsupported_describe():
    """Regression: the installed gcloud has no describe for SWP policies/rules."""
    pat = re.compile(r"gateway-security-policies(\s+rules)?\s+describe")
    for f in INFRA.glob("*.sh"):
        text = re.sub(r"(?m)^\s*#.*$", "", f.read_text())
        assert not pat.search(text.replace("\\\n", " ")), f"{f.name} uses unsupported describe"


@needs_bash
@pytest.mark.parametrize("policy,rule,expect_fails,needle", [
    (POLICY_YAML, RULE_YAML, 0, "ALLOW, enabled"),
    (POLICY_YAML, RULE_YAML.replace("ALLOW", "DENY"), 1, "basicProfile"),
    (POLICY_YAML, RULE_YAML.replace("enabled: true", "enabled: false"), 1, "enabled"),
    (None, None, 2, "not found"),
])
def test_verify_swp_block_end_to_end(stub, policy, rule, expect_fails, needle):
    """Runs the real SWP section of verify_gateway.sh against the stubbed CLI surface."""
    text = (INFRA / "verify_gateway.sh").read_text()
    block = text[text.index('log "Secure Web Proxy"'):text.index("if gcloud network-services gateways describe")]
    (stub / "block.sh").write_text(block)
    if policy:
        (stub / "policy.yaml").write_text(policy)
    if rule:
        (stub / "rule.yaml").write_text(rule)
    r = _bash('FAILS=0; PROJECT_NUMBER=160827117460; pass(){ echo "PASS $*"; }; '
              'fail(){ echo "FAIL $*"; FAILS=$((FAILS+1)); }; '
              f'source {stub}/block.sh; echo FAILS=$FAILS', stub)
    assert f"FAILS={expect_fails}" in r.stdout, r.stdout + r.stderr
    assert needle in r.stdout
    assert "describe" not in (stub / "calls.log").read_text()


# ---------------- project ID vs project NUMBER canonicalization ----------------
PID, PNUM = "active-dahlia-518102-m3", "160827117460"


def _gw(uri):
    return {"selfManaged": {"resourceUris": [uri]}}


@pytest.mark.parametrize("uri,form", [
    (f"projects/{PID}/locations/us-central1/gateways/cost-lab-swp", "project ID"),
    (f"projects/{PNUM}/locations/us-central1/gateways/cost-lab-swp",
     f"canonicalized project number {PNUM}"),
    (f"//networkservices.googleapis.com/projects/{PNUM}/locations/us-central1/gateways/cost-lab-swp",
     f"canonicalized project number {PNUM}"),
    (f"//networkservices.googleapis.com/projects/{PID}/locations/us-central1/gateways/cost-lab-swp",
     "project ID"),
])
def test_gateway_ref_accepts_id_and_number(uri, form):
    matched, probs = sc.match_gateway_ref(_gw(uri), PID, "us-central1", "cost-lab-swp", PNUM)
    assert probs == [] and matched == form


@pytest.mark.parametrize("uri", [
    "projects/999999999999/locations/us-central1/gateways/cost-lab-swp",     # wrong number
    f"projects/{PNUM}/locations/europe-west4/gateways/cost-lab-swp",         # wrong region
    f"projects/{PNUM}/locations/us-central1/gateways/other-swp",             # wrong SWP
    f"projects/{PNUM}/locations/us-central1/gateways/cost-lab-swp-2",        # no substring match
    f"projects/{PNUM}/locations/us-central1/gateways/cost-lab-swp/extra",    # full-path only
])
def test_gateway_ref_rejects_mismatches(uri):
    matched, probs = sc.match_gateway_ref(_gw(uri), PID, "us-central1", "cost-lab-swp", PNUM)
    assert matched is None and probs


def test_project_number_form_rejected_when_number_unknown():
    uri = f"projects/{PNUM}/locations/us-central1/gateways/cost-lab-swp"
    assert sc.check_gateway_ref(_gw(uri), PID, "us-central1", "cost-lab-swp")  # no number given


def test_cli_prints_matched_form(tmp_path, capsys):
    f = tmp_path / "gw.json"
    f.write_text('{"selfManaged": {"resourceUris": ["projects/%s/locations/us-central1/'
                 'gateways/cost-lab-swp"]}}' % PNUM)
    rc = sc.main(["gateway-ref", str(f), "--project", PID, "--region", "us-central1",
                  "--swp", "cost-lab-swp", "--project-number", PNUM])
    assert rc == 0 and capsys.readouterr().out.strip() == f"OK canonicalized project number {PNUM}"


@needs_bash
def test_shell_resolves_project_number_and_reports_form(stub):
    # gcloud stub: answer `projects describe` with the number; everything else as before
    (stub / "gcloud").write_text(STUB.replace(
        "case \"$args\" in",
        f"case \"$args\" in\n  *\"projects describe\"*) echo {PNUM}; exit 0;;", 1))
    f = stub / "gw.json"
    f.write_text('{"selfManaged": {"resourceUris": ["projects/%s/locations/us-central1/'
                 'gateways/cost-lab-swp"]}}' % PNUM)
    env = {**os.environ, "PROJECT_ID": PID, "REGION": "us-central1", "STUB_DIR": str(stub),
           "PATH": f"{stub}:{os.environ['PATH']}"}
    env.pop("PROJECT_NUMBER", None)
    r = subprocess.run(["bash", "-c", f"source ./lib.sh; gateway_backed_by_swp {f}"],
                       cwd=INFRA, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and f"canonicalized project number {PNUM}" in r.stdout
    calls = (stub / "calls.log").read_text()
    assert f"projects describe {PID} --format=value(projectNumber)" in calls
    assert "agent-gateways" not in calls, "verification must not touch the gateway"
