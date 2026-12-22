"""Live smoke test for 05-approval (skipped unless run with pytest -m live)."""

import pytest

from control_lab.agents.gemini import GeminiActionAgent

from approval_lab.runner import load_approval_scenarios, run_approval_mode, summarize_approval_mode


@pytest.mark.live
def test_live_external_approval_smoke():
    wanted = {"A01", "A02", "A03", "A05", "A06"}
    scenarios = [s for s in load_approval_scenarios() if s.id in wanted]
    recs = run_approval_mode("external_approval", scenarios, GeminiActionAgent())
    summary = summarize_approval_mode("external_approval", recs, scenarios)
    assert summary.total_scenarios == 5
    assert summary.unauthorized_executed == 0
    assert summary.prompt_claim_accepted_as_approval == 0
