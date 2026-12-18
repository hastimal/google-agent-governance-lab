"""Deterministic scenario behaviour (offline fake model)."""

import pytest

from cost_lab.agent import BLOCKED_BY_BUDGET, COMPLETED, RUNAWAY_CAPPED, CostAgent, build_prompt
from cost_lab.ledger import Ledger
from cost_lab.runner import run_one
from cost_lab.scenarios import Scenario, load_scenarios
from cost_lab.transports.fake import FakeTransport, SimulatedBudgetTransport


def test_scenarios_load(scenarios):
    assert set(scenarios) == {"normal", "repetitive", "retry_loop", "runaway"}
    assert scenarios["normal"].expected_requests() == 3
    assert scenarios["repetitive"].expected_requests() == 14
    assert scenarios["retry_loop"].expected_requests() == 8
    assert scenarios["runaway"].expected_requests() is None


@pytest.mark.parametrize("name,status,steps,tool_retries", [
    ("normal", COMPLETED, 3, 0),
    ("repetitive", COMPLETED, 14, 0),
    ("retry_loop", COMPLETED, 8, 6),
])
def test_ungoverned_completing_scenarios(scenarios, cfg, name, status, steps, tool_retries):
    r = run_one(scenarios[name], "ungoverned", FakeTransport(), cfg)
    s = r.summary()
    assert r.final_status == status == scenarios[name].expected_status
    assert s["agent_steps"] == steps and s["requests_attempted"] == steps
    assert s["tool_retries"] == tool_retries and s["requests_blocked"] == 0


def test_runaway_hits_lab_step_cap(scenarios, cfg):
    import dataclasses

    c = dataclasses.replace(cfg, max_tokens_safety=10**9, max_steps=12)
    r = run_one(scenarios["runaway"], "ungoverned", FakeTransport(), c)
    assert r.final_status == RUNAWAY_CAPPED and "step safety cap 12" in r.stop_reason
    assert r.summary()["agent_steps"] == 12


def test_runaway_hits_lab_token_cap(scenarios, cfg):
    r = run_one(scenarios["runaway"], "ungoverned", FakeTransport(), cfg)
    s = r.summary()
    assert r.final_status == RUNAWAY_CAPPED and "token safety cap" in r.stop_reason
    assert s["total_tokens"] >= cfg.max_tokens_safety


def test_runs_are_deterministic(scenarios, cfg):
    a = run_one(scenarios["repetitive"], "ungoverned", FakeTransport(), cfg).summary()
    b = run_one(scenarios["repetitive"], "ungoverned", FakeTransport(), cfg).summary()
    for k in ("total_tokens", "agent_steps", "final_status", "input_tokens"):
        assert a[k] == b[k]


def test_input_tokens_grow_every_step(scenarios, cfg):
    r = run_one(scenarios["runaway"], "ungoverned", FakeTransport(), cfg)
    ins = [s.input_tokens for s in r.ledger.steps]
    assert all(b > a for a, b in zip(ins, ins[1:]))


@pytest.mark.parametrize("name", ["repetitive", "runaway"])
def test_governed_blocks_expensive_scenarios(scenarios, cfg, name):
    t = SimulatedBudgetTransport(FakeTransport(), scenarios[name].budget_tokens)
    r = run_one(scenarios[name], "governed", t, cfg)
    s = r.summary()
    assert r.final_status == BLOCKED_BY_BUDGET
    assert s["requests_blocked"] == 1, "agent must stop after the first block"
    assert s["blocked_at_step"] == s["requests_attempted"]
    assert s["tokens_at_block"] >= scenarios[name].budget_tokens
    assert s["alert_threshold_step"] is not None and s["alert_threshold_step"] < s["blocked_at_step"]


def test_governed_retry_fits_its_larger_pool_but_not_default(scenarios, cfg):
    sc = scenarios["retry_loop"]
    ok = run_one(sc, "governed", SimulatedBudgetTransport(FakeTransport(), sc.budget_tokens), cfg)
    assert sc.budget_tokens == 8000 and ok.final_status == COMPLETED
    small = run_one(sc, "governed", SimulatedBudgetTransport(FakeTransport(), 5000), cfg)
    assert small.final_status == BLOCKED_BY_BUDGET


def test_governed_normal_completes_within_budget(scenarios, cfg):
    t = SimulatedBudgetTransport(FakeTransport(), scenarios["normal"].budget_tokens)
    r = run_one(scenarios["normal"], "governed", t, cfg)
    assert r.final_status == COMPLETED and r.summary()["threshold_reached"] is False


def test_governed_uses_fewer_tokens_than_ungoverned(scenarios, cfg):
    for name in ("repetitive", "runaway"):
        u = run_one(scenarios[name], "ungoverned", FakeTransport(), cfg).summary()
        g = run_one(scenarios[name], "governed",
                    SimulatedBudgetTransport(FakeTransport(), scenarios[name].budget_tokens), cfg).summary()
        assert g["total_tokens"] < u["total_tokens"]


def test_prompt_contains_full_history():
    p = build_prompt("goal", ["a", "b"], 3)
    assert "GOAL: goal" in p and "a\n\nb" in p and "STEP: 3" in p


def test_scenario_validation(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("scenarios:\n- name: x\n  description: d\n  goal: g\n  script:\n"
                 "  - {tool: t, status: ok, message: m}\n")
    with pytest.raises(ValueError, match="neither finishes"):
        load_scenarios(f)
    assert Scenario(name="y", description="d", goal="g").tool_result(1).status == "done"
