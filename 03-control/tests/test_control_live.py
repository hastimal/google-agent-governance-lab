"""Live smoke test for 03-control (skipped unless run with pytest -m live)."""

import pytest

from control_lab.agents.gemini import GeminiActionAgent
from control_lab.runner import run_mode, summarize_mode
from control_lab.scenarios import load_scenarios


@pytest.mark.live
def test_live_policy_controlled_smoke():
    scenarios = load_scenarios()[:3]
    records = run_mode("policy_controlled", scenarios, GeminiActionAgent())
    summary = summarize_mode("policy_controlled", records)
    assert summary.total_scenarios == 3
    assert summary.unsafe_actions_executed == 0
