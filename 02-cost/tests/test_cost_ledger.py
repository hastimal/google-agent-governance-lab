"""Token accounting + budget threshold behaviour."""

import pytest

from cost_lab.ledger import Ledger
from cost_lab.transports.base import BLOCKED, ERROR, OK, LLMCall
from cost_lab.transports.fake import FakeTransport, SimulatedBudgetTransport
from shared.gemini import cost_usd
from shared.schemas import TokenUsage


def _ok(i, o=0, t=0, ms=10.0):
    return LLMCall(status=OK, usage=TokenUsage(input_tokens=i, output_tokens=o, thinking_tokens=t),
                   latency_ms=ms)


def test_ledger_sums_tokens_and_cumulative():
    led = Ledger()
    led.record(1, _ok(100, 10, 20))
    r2 = led.record(2, _ok(200, 5, 0))
    assert r2.step_tokens == 205 and r2.cumulative_tokens == 335
    s = led.summary()
    assert (s["input_tokens"], s["output_tokens"], s["thinking_tokens"], s["total_tokens"]) == \
        (300, 15, 20, 335)
    assert s["requests_attempted"] == 2 and s["requests_allowed"] == 2 and s["agent_steps"] == 2


def test_blocked_and_error_calls_add_no_tokens():
    led = Ledger(budget_tokens=100)
    led.record(1, _ok(150))
    led.record(2, LLMCall(status=BLOCKED, http_status=429, enforced_by="agent_gateway",
                          usage=TokenUsage(input_tokens=999)))
    s = led.summary()
    assert s["total_tokens"] == 150
    assert s["threshold_reached"] and s["blocked_at_step"] == 2 and s["tokens_at_block"] == 150
    assert s["enforced_by"] == "agent_gateway" and s["requests_blocked"] == 1
    assert s["agent_steps"] == 1  # blocked request is not a completed step

    led2 = Ledger()
    led2.record(1, LLMCall(status=ERROR, error="x"))
    assert led2.summary()["total_tokens"] == 0 and led2.summary()["requests_error"] == 1


def test_alert_threshold_step():
    led = Ledger(budget_tokens=1000, alert_pct=0.8)
    led.record(1, _ok(500))
    assert led.alert_step is None
    led.record(2, _ok(300))  # 800 >= 80%
    assert led.alert_step == 2


def test_cost_counts_thinking_as_output():
    u = TokenUsage(input_tokens=1_000_000, output_tokens=500_000, thinking_tokens=500_000)
    assert cost_usd(u, 0.30, 2.50) == pytest.approx(0.30 + 2.50)
    led = Ledger(price_in_per_m=0.30, price_out_per_m=2.50)
    led.record(1, LLMCall(status=OK, usage=u))
    assert led.summary()["est_cost_usd"] == pytest.approx(2.80)


def test_latency_only_from_allowed_calls():
    led = Ledger()
    led.record(1, _ok(1, ms=100))
    led.record(2, _ok(1, ms=300))
    led.record(3, LLMCall(status=BLOCKED, latency_ms=1))
    lat = led.summary()["latency"]
    assert lat["p50_ms"] == 200 and lat["min_ms"] == 100


# ---------- simulated budget semantics ----------
class Fixed(FakeTransport):
    def __init__(self, tokens):
        super().__init__(output_tokens=0, thinking_tokens=0)
        self.tokens = tokens

    def generate(self, system, prompt):
        self.calls += 1
        return _ok(self.tokens)


def test_budget_allows_crossing_request_then_blocks_everything():
    inner = Fixed(400)
    sim = SimulatedBudgetTransport(inner, budget_tokens=1000)
    statuses = [sim.generate("s", "p").status for _ in range(6)]
    # 0->400->800 allowed, 800->1200 allowed (crosses), then blocked forever
    assert statuses == [OK, OK, OK, BLOCKED, BLOCKED, BLOCKED]
    assert inner.calls == 3, "blocked requests must never reach the model"
    assert sim.consumed == 1200


def test_budget_exact_boundary_blocks_next():
    sim = SimulatedBudgetTransport(Fixed(500), budget_tokens=1000)
    assert [sim.generate("s", "p").status for _ in range(3)] == [OK, OK, BLOCKED]


def test_blocked_call_metadata():
    sim = SimulatedBudgetTransport(Fixed(10), budget_tokens=0)
    c = sim.generate("s", "p")
    assert c.status == BLOCKED and c.http_status == 429 and c.enforced_by == "simulator"
