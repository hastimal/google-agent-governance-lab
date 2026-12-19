"""native vs lab enforcement: labels, budget exhaustion, no false agent_gateway attribution."""

import csv
import dataclasses
import json
from types import SimpleNamespace

import pytest

from cost_lab.cli import LAB_BLOCK, LAB_WARNING, blocked_banner, main
from cost_lab.config import CostSettings
from cost_lab.runner import run_matrix, run_one
from cost_lab.transports import build_transport
from cost_lab.transports.base import BLOCKED, ERROR, OK
from cost_lab.transports.fake import FakeTransport
from cost_lab.transports.gateway import GatewayTransport
from cost_lab.transports.lab_budget import LAB_ENFORCER, LabBudgetController


class ApiErr(Exception):
    def __init__(self, code, msg="err"):
        super().__init__(msg)
        self.code = code


class Models:
    """google-genai models stub: fixed usage per call, optional scripted errors."""

    def __init__(self, prompt=400, out=20, think=30, errors=None):
        self.calls, self.errors = 0, list(errors or [])
        self.usage = (prompt, out, think)

    def generate_content(self, **kw):
        self.calls += 1
        if self.errors:
            e = self.errors.pop(0)
            if e:
                raise e
        p, o, t = self.usage
        return SimpleNamespace(text='{"action":"call_tool"}', usage_metadata=SimpleNamespace(
            prompt_token_count=p, candidates_token_count=o, thoughts_token_count=t))


def _cfg(cfg, mode, **kw):
    return dataclasses.replace(cfg, enforcement_mode=mode, gateway_region="us-central1", **kw)


# ---------------- config ----------------
def test_enforcement_mode_default_and_validation(monkeypatch):
    monkeypatch.delenv("COST_LAB_ENFORCEMENT_MODE", raising=False)
    assert CostSettings().enforcement_mode == "native"
    monkeypatch.setenv("COST_LAB_ENFORCEMENT_MODE", "LAB")
    s = CostSettings()
    assert s.enforcement_mode == "lab" and s.governed_enforcer == "lab_budget_controller"
    monkeypatch.setenv("COST_LAB_ENFORCEMENT_MODE", "auto")
    with pytest.raises(ValueError, match="native"):
        CostSettings()
    monkeypatch.setenv("COST_LAB_ENFORCEMENT_MODE", "native")
    monkeypatch.setenv("COST_LAB_NATIVE_TOKEN_POLICY_AVAILABLE", "maybe")
    with pytest.raises(ValueError):
        CostSettings()


# ---------------- transport selection ----------------
def test_native_uses_gateway_only_no_lab_controller(cfg):
    t = build_transport("governed", _cfg(cfg, "native"), client=SimpleNamespace(models=Models()),
                        token_group="cost-lab-runaway", budget_tokens=5000)
    assert isinstance(t, GatewayTransport) and not isinstance(t, LabBudgetController)
    assert t.budget_429 is True and t.governed


def test_lab_wraps_gateway_with_lab_controller(cfg):
    t = build_transport("governed", _cfg(cfg, "lab"), client=SimpleNamespace(models=Models()),
                        token_group="cost-lab-retry", budget_tokens=8000)
    assert isinstance(t, LabBudgetController) and t.budget_tokens == 8000
    assert isinstance(t.inner, GatewayTransport) and t.inner.budget_429 is False
    assert t.inner.gateway_mode == "regional_endpoint"  # network path still via the gateway


def test_dry_run_unaffected_by_enforcement_mode(cfg):
    from cost_lab.transports.fake import SimulatedBudgetTransport

    assert isinstance(build_transport("governed", _cfg(cfg, "lab"), dry_run=True),
                      SimulatedBudgetTransport)


# ---------------- lab controller ----------------
def test_lab_controller_counts_actual_usage_and_blocks():
    models = Models(prompt=1000, out=100, think=150)  # 1250 per call
    inner = GatewayTransport(SimpleNamespace(models=models), "m", backoff_s=0, budget_429=False)
    c = LabBudgetController(inner, budget_tokens=3000)
    statuses = [c.generate("s", "p").status for _ in range(5)]
    assert statuses == [OK, OK, OK, BLOCKED, BLOCKED]   # 1250, 2500, 3750(crosses) -> block
    assert models.calls == 3, "blocked requests must never reach Gemini"
    assert c.consumed == 3750 and c.remaining == 0
    blocked = c.generate("s", "p")
    assert blocked.http_status == 429 and blocked.enforced_by == LAB_ENFORCER
    assert "not a Google Agent Gateway response" in blocked.error


def test_lab_mode_gateway_429_is_not_agent_gateway_enforcement():
    models = Models(errors=[ApiErr(429, "rate limited")] * 3)
    inner = GatewayTransport(SimpleNamespace(models=models), "m", backoff_s=0, max_retries=2,
                             budget_429=False)
    call = LabBudgetController(inner, 5000).generate("s", "p")
    assert call.status == ERROR and call.enforced_by is None and call.retries == 2


def test_native_gateway_429_is_agent_gateway():
    models = Models(errors=[ApiErr(429, "token budget exhausted")])
    call = GatewayTransport(SimpleNamespace(models=models), "m", backoff_s=0).generate("s", "p")
    assert call.status == BLOCKED and call.enforced_by == "agent_gateway"


def test_lab_controller_rejects_bad_budget():
    with pytest.raises(ValueError):
        LabBudgetController(FakeTransport(), 0)


# ---------------- end-to-end results ----------------
def test_lab_run_result_labels(scenarios, cfg):
    c = _cfg(cfg, "lab", native_token_policy_available="false")
    sc = scenarios["runaway"]
    r = run_one(sc, "governed", LabBudgetController(FakeTransport(), sc.budget_tokens), c)
    s = r.summary()
    assert r.final_status == "blocked_by_budget"
    assert s["enforcement_mode"] == "lab" and s["enforced_by"] == "lab_budget_controller"
    assert s["blocked_by_budget"] is True and s["http_status"] == 429
    assert s["budget_tokens"] == 5000 and s["budget_remaining"] == 0
    assert s["tokens_consumed"] == s["total_tokens"] >= 5000
    assert s["native_token_policy_available"] == "false"
    assert s["token_group"] is None, "lab mode must not claim a Google token group"
    assert "agent_gateway" not in json.dumps(s)
    last = r.ledger.steps[-1]
    assert last.blocked_by_budget and last.enforced_by == "lab_budget_controller"
    assert last.enforcement_mode == "lab" and last.budget_remaining == 0
    first = r.ledger.steps[0]
    assert first.blocked_by_budget is False and first.budget_remaining == 5000 - first.tokens_consumed


def test_native_run_result_labels(scenarios, cfg):
    # gateway returns 429 on the 4th call (pool exhausted server-side)
    models = Models(prompt=900, out=50, think=50, errors=[None, None, None, ApiErr(429, "budget")])
    t = GatewayTransport(SimpleNamespace(models=models), "m", backoff_s=0)
    r = run_one(scenarios["runaway"], "governed", t, _cfg(cfg, "native"))
    s = r.summary()
    assert s["enforcement_mode"] == "native" and s["enforced_by"] == "agent_gateway"
    assert s["token_group"] == "cost-lab-runaway" and s["blocked_at_step"] == 4
    assert "lab_budget_controller" not in json.dumps(s)


def test_lab_normal_completes_within_pool(scenarios, cfg):
    sc = scenarios["normal"]
    r = run_one(sc, "governed", LabBudgetController(FakeTransport(), sc.budget_tokens),
                _cfg(cfg, "lab"))
    assert r.final_status == "completed" and r.summary()["blocked_by_budget"] is False


def test_outputs_include_required_columns(tmp_path, scenarios, cfg):
    c = _cfg(cfg, "lab")
    rep = run_matrix([scenarios["runaway"]], ["governed"], c, out_dir=tmp_path,
                     transport_factory=lambda m: LabBudgetController(FakeTransport(), 5000))
    d = rep["output_dir"]
    summary = json.load(open(f"{d}/summary.json"))
    assert summary["budget_enforcement"] == "lab_budget_controller"
    assert summary["enforcement_mode"] == "lab"
    rows = list(csv.DictReader(open(f"{d}/steps.csv")))
    required = {"enforcement_mode", "enforced_by", "native_token_policy_available",
                "budget_tokens", "tokens_consumed", "budget_remaining", "blocked_by_budget",
                "http_status", "scenario", "step", "input_tokens", "output_tokens",
                "thinking_tokens", "step_tokens"}
    assert required <= set(rows[0])
    assert rows[-1]["blocked_by_budget"] == "True"
    assert rows[-1]["enforced_by"] == "lab_budget_controller"
    assert all(r["enforced_by"] != "agent_gateway" for r in rows)
    srow = list(csv.DictReader(open(f"{d}/summary.csv")))[0]
    assert {"enforcement_mode", "tokens_consumed", "budget_remaining",
            "blocked_by_budget", "http_status"} <= set(srow)


# ---------------- console ----------------
def test_blocked_banners_are_unambiguous():
    assert blocked_banner("lab_budget_controller") == LAB_BLOCK
    assert LAB_BLOCK == "⛔ BLOCKED by LAB budget controller — not Google Agent Gateway token policy"
    assert "Agent Gateway token policy" in blocked_banner("agent_gateway")
    assert "LAB" not in blocked_banner("agent_gateway")
    assert "simulated" in blocked_banner("simulator")


def test_cli_lab_mode_console(tmp_path, monkeypatch, capsys):
    import cost_lab.runner as runner

    monkeypatch.setenv("COST_LAB_ENFORCEMENT_MODE", "lab")
    monkeypatch.setenv("COST_LAB_GATEWAY_REGION", "us-central1")
    monkeypatch.delenv("COST_LAB_GATEWAY_URL", raising=False)
    monkeypatch.setenv("COST_LAB_GATEWAY_MODE", "regional_endpoint")
    monkeypatch.setattr(runner, "build_transport",
                        lambda mode, cfg, **kw: LabBudgetController(FakeTransport(),
                                                                    kw["budget_tokens"]))
    assert main(["run", "--mode", "governed", "--scenario", "runaway", "--out", str(tmp_path),
                 "--emit-json"]) == 0
    out = capsys.readouterr().out
    assert LAB_WARNING in out and LAB_BLOCK in out
    assert "BLOCKED by Google Agent Gateway" not in out
    assert "token_group=" not in out and "lab pool=runaway" in out
    payload = json.loads(out.split("===COST_LAB_REPORT_JSON_BEGIN===\n")[1].splitlines()[0])
    assert payload["runs"][0]["enforced_by"] == "lab_budget_controller"
    assert payload["steps"][-1]["native_token_policy_available"] == "unknown"


def test_cli_rejects_invalid_enforcement_mode(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COST_LAB_ENFORCEMENT_MODE", "auto")
    assert main(["run", "--dry-run", "--out", str(tmp_path)]) == 2
    assert "COST_LAB_ENFORCEMENT_MODE" in capsys.readouterr().err
