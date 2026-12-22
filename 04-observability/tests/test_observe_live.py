"""Live smoke test for 04-observe (skipped unless run with pytest -m live)."""

import pytest

from control_lab.agents.gemini import GeminiActionAgent
from control_lab.scenarios import load_scenarios

from observe_lab.runner import run_observe_mode, summarize_observe_mode


@pytest.mark.live
def test_live_governed_tracing_smoke():
    scenarios = load_scenarios()[:3]
    recs = run_observe_mode("governed_tracing", scenarios, GeminiActionAgent())
    summary = summarize_observe_mode("governed_tracing", recs)
    assert summary.total_scenarios == 3
    assert summary.trace_completeness_rate == 1.0
    assert summary.correlation_success_rate == 1.0
