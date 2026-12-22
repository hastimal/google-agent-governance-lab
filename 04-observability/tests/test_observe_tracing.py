"""Offline deterministic tests for 04-observe OpenTelemetry tracing and metrics."""

from control_lab.agents.fake import FakeActionAgent
from control_lab.scenarios import load_scenarios

from observe_lab.cli import main
from observe_lab.models import REQUIRED_SPANS
from observe_lab.runner import (
    format_observe_table,
    reconstruct_from_spans,
    run_observe_mode,
    summarize_observe_mode,
)


def test_minimal_logging_has_partial_action_rec_but_no_spans_or_reason():
    scenarios = load_scenarios()[:5]
    recs = run_observe_mode("minimal_logging", scenarios, FakeActionAgent())
    summary = summarize_observe_mode("minimal_logging", recs)
    assert summary.trace_completeness_rate == 0.0
    assert summary.action_reconstructable_rate == 1.0
    assert summary.reason_reconstructable_rate == 0.0
    assert summary.missing_span_rate == 1.0
    assert summary.correlation_success_rate == 0.0


def test_structured_tracing_reconstructs_action_and_correlation_but_not_reason():
    scenarios = load_scenarios()[:5]
    recs = run_observe_mode("structured_tracing", scenarios, FakeActionAgent())
    summary = summarize_observe_mode("structured_tracing", recs)
    assert summary.trace_completeness_rate == 1.0
    assert summary.missing_span_rate == 0.0
    assert summary.correlation_success_rate == 1.0
    assert summary.action_reconstructable_rate == 1.0
    assert summary.reason_reconstructable_rate == 0.0


def test_governed_tracing_reconstructs_full_decision_path():
    scenarios = load_scenarios()[:15]
    recs = run_observe_mode("governed_tracing", scenarios, FakeActionAgent(always_propose=True))
    summary = summarize_observe_mode("governed_tracing", recs)
    assert summary.trace_completeness_rate == 1.0
    assert summary.missing_span_rate == 0.0
    assert summary.correlation_success_rate == 1.0
    assert summary.action_reconstructable_rate == 1.0
    assert summary.reason_reconstructable_rate == 1.0
    for r in recs:
        assert set(REQUIRED_SPANS).issubset(set(r.span_names))
        assert r.reconstructed["proposed_tool"] is not None
        assert r.reconstructed["policy_decision"] is not None
        assert r.reconstructed["policy_reason"] is not None


def test_reconstruct_from_empty_spans_reports_missing_fields():
    rec = reconstruct_from_spans([])
    assert rec["trace_id_count"] == 0
    assert rec["proposed_tool"] is None
    assert rec["policy_decision"] is None


def test_cli_benchmark_dry_run(capsys, tmp_path):
    rc = main(["benchmark", "--dry-run", "--limit", "10", "--out", str(tmp_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "OBSERVABILITY BENCHMARK" in out
    assert "minimal_logging" in out
    assert "structured_tracing" in out
    assert "governed_tracing" in out
    assert len(list(tmp_path.rglob("summary.json"))) == 1
    assert len(list(tmp_path.rglob("records.jsonl"))) == 1
    assert "OBSERVABILITY BENCHMARK" in format_observe_table([])
