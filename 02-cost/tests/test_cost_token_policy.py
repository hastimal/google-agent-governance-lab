"""Offline tests for infra/token_policy.py with mocked gcloud + REST responses."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[1] / "infra"
spec = importlib.util.spec_from_file_location("token_policy", INFRA / "token_policy.py")
tp = importlib.util.module_from_spec(spec)
sys.modules["token_policy"] = tp
spec.loader.exec_module(tp)

METHOD_NOT_FOUND = "ERROR: (gcloud.alpha.network-security.token-aggregation-policies.import) " \
                   "NOT_FOUND: Method not found."
TARGET = "//networkservices.googleapis.com/projects/p/locations/us-central1/agentGateways/gw"


@pytest.fixture
def policy_file(tmp_path):
    f = tmp_path / "agg.yaml"
    f.write_text(f'target:\n  resources:\n    - "{TARGET}"\nrules:\n  - tokenGroup: "Default"\n')
    return str(f)


class Fake:
    """Scripted gcloud runner + HTTP transport."""

    def __init__(self, gcloud=None, http=None):
        self.gcloud = gcloud or {}      # verb -> Result
        self.http_script = list(http or [])
        self.cmds, self.requests = [], []

    def run(self, cmd):
        self.cmds.append(cmd)
        if cmd[:3] == ["gcloud", "auth", "print-access-token"]:
            return tp.Result(0, "TOKEN\n", "")
        return self.gcloud.get(cmd[4], tp.Result(1, "", "ERROR: NOT_FOUND: resource not found"))

    def http(self, method, url, token, project, body=None):
        self.requests.append((method, url, body))
        assert token == "TOKEN" and project == "p"
        return self.http_script.pop(0)


def applier(fake, src="", **kw):
    return tp.PolicyApplier("aggregation", "cost-lab-aggregation", "p", "us-central1", src,
                            run=fake.run, http=fake.http, sleep=lambda s: None,
                            log=lambda s: None, **kw)


# ---------------- classification ----------------
@pytest.mark.parametrize("msg,status,expected", [
    (METHOD_NOT_FOUND, None, "method_unavailable"),
    ("ERROR: (gcloud.alpha) Invalid choice: 'token-aggregation-policies'.", None, "cli_surface"),
    ("You do not currently have this command group installed.", None, "cli_surface"),
    ("PERMISSION_DENIED: Permission 'networksecurity.x.create' denied", None, "iam"),
    ("Forbidden", 403, "iam"),
    ("INVALID_ARGUMENT: Invalid JSON payload received. Unknown name \"rulez\"", None, "schema"),
    ("bad", 400, "schema"),
    ("Internal error", 500, "other"),
])
def test_classify(msg, status, expected):
    assert tp.classify(msg, status) == expected


# ---------------- gcloud primary path ----------------
def test_gcloud_success_no_rest(policy_file):
    f = Fake(gcloud={"import": tp.Result(0, "", "")})
    assert applier(f, policy_file).apply() == "gcloud"
    assert f.requests == []
    imp = next(c for c in f.cmds if c[4] == "import")
    assert imp[:4] == ["gcloud", "alpha", "network-security", "token-aggregation-policies"]
    assert f"--source={policy_file}" in imp


@pytest.mark.parametrize("err,cat", [
    ("PERMISSION_DENIED: caller lacks permission", "iam"),
    ("INVALID_ARGUMENT: Unknown name \"rulez\"", "schema"),
    ("UNAVAILABLE: connection reset", "other"),
])
def test_gcloud_non_fallback_failures_raise_without_rest(policy_file, err, cat):
    f = Fake(gcloud={"import": tp.Result(1, "", err)})
    with pytest.raises(tp.PolicyError) as e:
        applier(f, policy_file).apply()
    assert e.value.category == cat and e.value.source == "gcloud"
    assert f.requests == [], "IAM/schema/other errors must not trigger the REST fallback"


# ---------------- REST fallback ----------------
def test_method_not_found_falls_back_to_rest_and_polls(policy_file):
    op = {"name": "projects/p/locations/us-central1/operations/op1", "done": False}
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(200, op), (200, {**op, "done": False}),
                   (200, {**op, "done": True, "response": {"name": "x"}})])
    assert applier(f, policy_file).apply() == "rest"
    method, url, body = f.requests[0]
    assert method == "POST"
    assert url == (f"{tp.API}/projects/p/locations/us-central1/tokenAggregationPolicies"
                   "?tokenAggregationPolicyId=cost-lab-aggregation")
    assert body == {"target": {"resources": [TARGET]}, "rules": [{"tokenGroup": "Default"}]}
    json.dumps(body)  # YAML converted to JSON-serialisable data
    assert [r[0] for r in f.requests[1:]] == ["GET", "GET"]
    assert f.requests[1][1] == f"{tp.API}/{op['name']}"


def test_cli_surface_falls_back_to_rest(policy_file):
    f = Fake(gcloud={"import": tp.Result(2, "", "ERROR: Invalid choice: 'token-aggregation-policies'")},
             http=[(200, {"name": "operations/o", "done": True})])
    assert applier(f, policy_file).apply() == "rest"


def test_rest_conflict_patches_existing(policy_file):
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(409, {"error": {"code": 409, "status": "ALREADY_EXISTS", "message": "exists"}}),
                   (200, {"name": "operations/o", "done": True})])
    assert applier(f, policy_file).apply() == "rest"
    method, url, _ = f.requests[1]
    assert method == "PATCH" and url.endswith(
        "/tokenAggregationPolicies/cost-lab-aggregation?updateMask=rules,target")


def test_both_method_not_found_gives_preview_diagnostic(policy_file):
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(404, {"error": {"code": 404, "status": "NOT_FOUND",
                                    "message": "Method not found."}})])
    with pytest.raises(tp.PolicyError) as e:
        applier(f, policy_file).apply()
    assert e.value.category == "method_unavailable" and e.value.source == "gcloud+rest"
    assert "Preview API" in e.value.message and "NOT created" in e.value.message


@pytest.mark.parametrize("status,payload,cat", [
    (403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": "denied"}}, "iam"),
    (400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "bad field"}}, "schema"),
    (500, {"error": {"code": 500, "status": "INTERNAL", "message": "boom"}}, "other"),
])
def test_rest_failures_are_classified(policy_file, status, payload, cat):
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)}, http=[(status, payload)])
    with pytest.raises(tp.PolicyError) as e:
        applier(f, policy_file).apply()
    assert e.value.category == cat and e.value.source == "rest"


@pytest.mark.parametrize("code,cat", [(7, "iam"), (3, "schema"), (13, "other")])
def test_operation_error_is_failure_not_success(policy_file, code, cat):
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(200, {"name": "operations/o", "done": False}),
                   (200, {"name": "operations/o", "done": True,
                          "error": {"code": code, "message": "op failed"}})])
    with pytest.raises(tp.PolicyError) as e:
        applier(f, policy_file).apply()
    assert e.value.category == cat


def test_operation_timeout(policy_file):
    pending = (200, {"name": "operations/o", "done": False})
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)}, http=[pending] * 10)
    with pytest.raises(tp.PolicyError, match="not done"):
        applier(f, policy_file, poll_interval=1, poll_timeout=3).apply()


def test_fallback_disabled(policy_file):
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)})
    with pytest.raises(tp.PolicyError, match="fallback disabled"):
        applier(f, policy_file, rest_fallback=False).apply()
    assert f.requests == []


def test_unrendered_placeholder_rejected_before_rest(tmp_path):
    src = tmp_path / "p.yaml"
    src.write_text('target:\n  resources: ["//x/projects/PROJECT_ID/locations/REGION/agentGateways/g"]\n')
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND)})
    with pytest.raises(tp.PolicyError) as e:
        applier(f, str(src)).apply()
    assert e.value.category == "schema" and f.requests == []


def test_budget_kind_uses_budget_endpoint(tmp_path):
    src = tmp_path / "b.yaml"
    src.write_text(f'target:\n  resources: ["{TARGET}"]\ntokenPools: []\n')
    f = Fake(gcloud={"import": tp.Result(1, "", METHOD_NOT_FOUND.replace("aggregation", "budget"))},
             http=[(200, {"name": "operations/o", "done": True})])
    a = tp.PolicyApplier("budget", "cost-lab-budget", "p", "us-central1", str(src), run=f.run,
                         http=f.http, sleep=lambda s: None, log=lambda s: None)
    assert a.apply() == "rest"
    assert "/tokenBudgetPolicies?tokenBudgetPolicyId=cost-lab-budget" in f.requests[0][1]


# ---------------- describe / delete / exists ----------------
def test_describe_rest_fallback_and_absent():
    f = Fake(gcloud={"describe": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(200, {"name": "x", "target": {"resources": [TARGET]}})])
    assert applier(f).describe()["target"]["resources"] == [TARGET]
    f2 = Fake(gcloud={"describe": tp.Result(1, "", METHOD_NOT_FOUND)},
              http=[(404, {"error": {"code": 404, "status": "NOT_FOUND", "message": "not found"}})])
    assert applier(f2).describe() is None


def test_describe_both_method_not_found():
    f = Fake(gcloud={"describe": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(404, {"error": {"code": 404, "message": "Method not found."}})])
    with pytest.raises(tp.PolicyError) as e:
        applier(f).describe()
    assert e.value.category == "method_unavailable" and e.value.source == "gcloud+rest"


def test_delete_rest_fallback_polls():
    f = Fake(gcloud={"delete": tp.Result(1, "", METHOD_NOT_FOUND)},
             http=[(200, {"name": "operations/d", "done": False}),
                   (200, {"name": "operations/d", "done": True})])
    assert applier(f).delete() == "rest"
    assert f.requests[0][0] == "DELETE"


def test_main_exit_codes_and_output(policy_file, monkeypatch, capsys):
    f = Fake(gcloud={"describe": tp.Result(0, "projects/p/.../cost-lab-aggregation", ""),
                     "import": tp.Result(0, "", "")})
    monkeypatch.setattr(tp, "run_cmd", f.run)
    monkeypatch.setattr(tp.PolicyApplier.__init__, "__defaults__",
                        (True, f.run, f.http, lambda s: None, 3.0, 600.0, lambda s: None))
    rc = tp.main(["apply", "--kind", "aggregation", "--name", "cost-lab-aggregation",
                  "--project", "p", "--location", "us-central1", "--source", policy_file])
    out = capsys.readouterr().out
    assert rc == 0 and "existed=yes" in out and "applied-via=gcloud" in out

    f.gcloud["import"] = tp.Result(1, "", "PERMISSION_DENIED: nope")
    rc = tp.main(["apply", "--kind", "aggregation", "--name", "n", "--project", "p",
                  "--location", "us-central1", "--source", policy_file])
    assert rc == tp.EXIT["iam"] == 12
    assert "ERROR [iam]" in capsys.readouterr().err
