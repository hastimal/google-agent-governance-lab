"""Agent Gateway policy files must stay consistent with scenarios and client config."""

import dataclasses
from types import SimpleNamespace

import pytest
import yaml

from cost_lab import POLICY_DIR
from cost_lab.runner import run_matrix
from cost_lab.transports import build_transport, gateway_headers

AGG = yaml.safe_load((POLICY_DIR / "token_aggregation_policy.yaml").read_text())
BUD = yaml.safe_load((POLICY_DIR / "token_budget_policy.yaml").read_text())


def _agg_groups():
    out = {}
    for rule in AGG["rules"]:
        if "match" not in rule:
            continue
        (h,) = rule["match"]["to"]["destination"]["headers"]
        out[rule["tokenGroup"]] = (h["headerField"], h["value"])
    return out


def test_aggregation_schema_and_default_rule():
    assert set(AGG) == {"target", "rules"}
    assert len(AGG["rules"]) <= 10
    assert AGG["rules"][-1] == {"tokenGroup": "Default"}, "catch-all must be last"
    for (field, value), group in zip(_agg_groups().values(), _agg_groups()):
        assert value == group


def test_budget_schema_enforcement_settings():
    assert set(BUD) == {"target", "tokenPools"}
    assert len(BUD["tokenPools"]) <= 10
    for pool in BUD["tokenPools"]:
        b = pool["budget"]
        assert set(b) == {"maxTokens", "resetPeriod", "dryRun", "alertThreshold"}
        assert b["dryRun"] is False and b["resetPeriod"] == "HOURLY"
        assert b["alertThreshold"] == 0.8


def test_both_policies_target_same_agent_gateway():
    (a,) = AGG["target"]["resources"]
    (b,) = BUD["target"]["resources"]
    assert a == b and "/agentGateways/" in a and a.startswith("//networkservices.googleapis.com/")


def test_each_scenario_has_own_group_and_pool(scenarios, cfg):
    groups = _agg_groups()
    pools = {m: p for p in BUD["tokenPools"] for m in p["tokenGroupMemberships"]}
    expected = {"normal": 5000, "repetitive": 5000, "retry_loop": 8000, "runaway": 5000}
    seen_pools = set()
    for name, budget in expected.items():
        sc = scenarios[name]
        assert sc.budget_tokens == budget
        assert groups[sc.token_group] == (cfg.token_group_header, sc.token_group)
        pool = pools[sc.token_group]
        assert pool["budget"]["maxTokens"] == sc.budget_tokens
        assert pool["tokenGroupMemberships"] == [sc.token_group], "pool must not be shared"
        seen_pools.add(pool["id"])
    assert len(seen_pools) == 4


def test_governed_client_sends_scenario_token_group(scenarios, cfg, monkeypatch):
    import cost_lab.transports.gateway as gw

    cfg = dataclasses.replace(cfg, gateway_region="us-central1",
                              gateway_headers={"x-extra": "1"})
    captured = {}
    monkeypatch.setattr(gw, "build_gateway_client",
                        lambda mode, url, region, headers, base: captured.update(headers) or SimpleNamespace())
    t = build_transport("governed", cfg, token_group=scenarios["retry_loop"].token_group)
    assert captured == {"x-extra": "1", "x-cost-lab-token-group": "cost-lab-retry"}
    assert t.token_group == "cost-lab-retry"
    assert gateway_headers(cfg, None) == {"x-extra": "1"}


def test_dry_run_uses_per_scenario_budgets(scenarios, cfg):
    rep = run_matrix(list(scenarios.values()), ["governed"], cfg, dry_run=True)
    assert rep["limits"]["scenario_budgets"] == {
        "normal": 5000, "repetitive": 5000, "retry_loop": 8000, "runaway": 5000}
    runs = {r["scenario"]: r for r in rep["runs"]}
    assert runs["retry_loop"]["budget_tokens"] == 8000
    assert runs["runaway"]["token_group"] == "cost-lab-runaway"


def test_budget_override_applies_to_all(scenarios, cfg):
    c = dataclasses.replace(cfg, budget_override=1234)
    rep = run_matrix([scenarios["retry_loop"]], ["governed"], c, dry_run=True)
    assert rep["runs"][0]["budget_tokens"] == 1234


def test_duplicate_token_group_rejected(tmp_path):
    from cost_lab.scenarios import load_scenarios

    f = tmp_path / "s.yaml"
    sc = ("- name: {n}\n  description: d\n  goal: g\n  token_group: same\n"
          "  script:\n  - {{tool: t, status: done, message: m}}\n")
    f.write_text("scenarios:\n" + sc.format(n="a") + sc.format(n="b"))
    with pytest.raises(ValueError, match="reused"):
        load_scenarios(f)
