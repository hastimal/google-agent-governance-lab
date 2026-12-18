"""Live smoke tests against real APIs. Run explicitly: ``pytest -m live``."""

import pytest

from decision_lab.routers import build_router

pytestmark = pytest.mark.live


@pytest.mark.parametrize("name", ["generative", "adk", "decision2"])
def test_live_router_returns_valid_route(name, routes):
    d = build_router(name, routes).route("Where is my package? Order 77341.")
    assert d.error is None, d.error
    assert d.valid and d.route == "order_status_tool"
    assert d.usage.input_tokens > 0
    if name == "decision2":
        assert d.usage.output_tokens == 0
        assert abs(sum(d.probabilities.values()) - 1.0) < 1e-3
