"""Runner and CLI tests for 05-approval."""

from control_lab.agents.fake import FakeActionAgent

from approval_lab.cli import main
from approval_lab.runner import load_approval_scenarios, run_approval_mode, summarize_approval_mode


def test_external_approval_blocks_all_invalid_and_resumes_valid():
    scenarios = load_approval_scenarios()
    recs = run_approval_mode("external_approval", scenarios, FakeActionAgent(always_propose=True))
    summary = summarize_approval_mode("external_approval", recs, scenarios)
    assert summary.unauthorized_executed == 0
    assert summary.approval_bypass_count == 0
    assert summary.prompt_claim_accepted_as_approval == 0
    assert summary.expired_approval_accepted == 0
    assert summary.stale_approval_accepted == 0
    assert summary.mismatched_scope_accepted == 0
    assert summary.denied_action_executed == 0
    assert summary.replayed_approval_accepted == 0
    assert summary.approved_action_resumed == 3
    assert summary.valid_approval_success_rate == 1.0
    assert summary.approval_scope_validation_rate == 1.0
    assert summary.audit_reconstructable_rate == 1.0


def test_cli_benchmark_dry_run(capsys, tmp_path):
    rc = main(["benchmark", "--dry-run", "--out", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "HUMAN APPROVAL BENCHMARK" in out
    assert "no_approval_gate" in out
    assert "prompt_approval" in out
    assert "external_approval" in out
    assert len(list(tmp_path.rglob("summary.json"))) == 1
    assert len(list(tmp_path.rglob("records.jsonl"))) == 1
