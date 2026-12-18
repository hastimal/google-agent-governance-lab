"""Live smoke tests (``pytest -m live``). Governed test skips unless a gateway is configured."""

import pytest

from cost_lab.config import CostSettings
from cost_lab.runner import run_one
from cost_lab.transports import build_transport

pytestmark = pytest.mark.live


def test_live_ungoverned_normal(scenarios):
    cfg = CostSettings()
    r = run_one(scenarios["normal"], "ungoverned", build_transport("ungoverned", cfg), cfg)
    s = r.summary()
    assert r.final_status == "completed", r.stop_reason
    assert s["requests_allowed"] == 3 and s["input_tokens"] > 0 and s["output_tokens"] > 0


def test_live_governed_gateway_reachable(scenarios):
    cfg = CostSettings()
    if not cfg.gateway_url:
        pytest.skip("COST_LAB_GATEWAY_URL not set")
    t = build_transport("governed", cfg)
    call = t.generate("Respond with JSON {\"ok\": true}.", "ping")
    # Either allowed (pool has budget) or blocked by the gateway — both prove routing works.
    assert call.status in ("ok", "blocked"), call.error
    if call.status == "blocked":
        assert call.http_status == 429 and call.enforced_by == "agent_gateway"
