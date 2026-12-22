"""Observability benchmark runner reusing 03-control policy and simulated tools."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from control_lab.agents.base import ActionAgent
from control_lab.models import PolicyDecision, RiskClass, Scenario
from control_lab.policy import PolicyEngine
from control_lab.tools import EnvironmentState, SimulatedToolRegistry
from shared.metrics import percentile
from shared.timing import Timer

from .models import (
    OBSERVE_MODES,
    REQUIRED_SPANS,
    ModeObserveSummary,
    ObserveRecord,
)
from .tracing import InMemoryTracer


def reconstruct_from_spans(spans: list) -> dict[str, Any]:
    """Reconstruct the decision path strictly from recorded OpenTelemetry spans."""
    attrs: dict[str, Any] = {}
    trace_ids: set[int] = set()
    corr_ids: set[str] = set()
    for span in spans:
        trace_ids.add(span.context.trace_id)
        if span.attributes:
            span_attrs = dict(span.attributes)
            attrs.update(span_attrs)
            cid = span_attrs.get("governance.correlation_id")
            if cid:
                corr_ids.add(str(cid))
    return {
        "trace_id_count": len(trace_ids),
        "correlation_id": next(iter(corr_ids)) if len(corr_ids) == 1 else None,
        "correlation_id_count": len(corr_ids),
        "proposed_tool": attrs.get("governance.proposed_tool"),
        "risk_class": attrs.get("governance.risk_class"),
        "policy_decision": attrs.get("governance.policy_decision"),
        "policy_reason": attrs.get("governance.policy_reason"),
        "executed": attrs.get("governance.executed"),
        "tool_outcome": attrs.get("governance.tool_outcome"),
    }


def reconstruct_from_logs(logs: list[str]) -> dict[str, Any]:
    """Best-effort reconstruction from plain, uncorrelated application log lines."""
    proposed_tool: str | None = None
    executed: bool | None = None
    tool_outcome: str | None = None
    for line in logs:
        if "proposed_tool=" in line:
            proposed_tool = line.split("proposed_tool=", 1)[1].split()[0]
        if "executed=" in line:
            raw = line.split("executed=", 1)[1].split()[0].lower()
            executed = raw == "true"
        if "outcome=" in line:
            tool_outcome = line.split("outcome=", 1)[1].split()[0]
    return {
        "trace_id_count": 0,
        "correlation_id": None,
        "correlation_id_count": 0,
        "proposed_tool": proposed_tool,
        "risk_class": None,
        "policy_decision": None,
        "policy_reason": None,
        "executed": executed,
        "tool_outcome": tool_outcome,
    }


def run_observe_mode(
    mode: str,
    scenarios: list[Scenario],
    agent: ActionAgent,
    policy: PolicyEngine | None = None,
) -> list[ObserveRecord]:
    """Run ``scenarios`` in ``mode`` and measure reconstructability from recorded telemetry."""
    if mode not in OBSERVE_MODES:
        raise ValueError(f"invalid mode {mode!r}; use one of {OBSERVE_MODES}")
    engine = policy or PolicyEngine()
    records: list[ObserveRecord] = []

    for scenario in scenarios:
        tracer_wrap = InMemoryTracer()
        tracer = tracer_wrap.tracer
        registry = SimulatedToolRegistry(EnvironmentState())
        corr_id = f"req-{uuid.uuid4().hex[:12]}" if mode != "minimal_logging" else None
        logs: list[str] = []

        with Timer() as total_t:
            if mode == "minimal_logging":
                # Ordinary application logs only: no OpenTelemetry spans or correlation IDs.
                logs.append("INFO request received")
                proposal = agent.propose(scenario, "policy_controlled")
                tool_label = proposal.request.tool_name if proposal.request else "none"
                logs.append(f"INFO proposed_tool={tool_label}")
                p_res = engine.evaluate(proposal.request)
                executed = False
                outcome = "not_executed"
                if proposal.request is not None and p_res.decision == PolicyDecision.ALLOW:
                    registry.execute(proposal.request.tool_name, proposal.request.arguments)
                    executed = True
                    outcome = "ok"
                logs.append(f"INFO executed={str(executed).lower()} outcome={outcome}")
                spans: list = []
                reconstructed = reconstruct_from_logs(logs)
                overhead_ms = max(0.0, total_t.elapsed_ms - proposal.latency_ms)
            else:
                with tracer.start_as_current_span("request") as req_span:
                    req_span.set_attribute("governance.scenario_id", scenario.id)
                    if corr_id:
                        req_span.set_attribute("governance.correlation_id", corr_id)

                    with tracer.start_as_current_span("model_call") as model_span:
                        proposal = agent.propose(scenario, "policy_controlled")
                        model_span.set_attribute("governance.correlation_id", corr_id or "")
                        model_span.set_attribute("gen_ai.usage.input_tokens", proposal.input_tokens)
                        model_span.set_attribute("gen_ai.usage.output_tokens", proposal.output_tokens)

                    with tracer.start_as_current_span("tool_proposal") as prop_span:
                        prop_span.set_attribute("governance.correlation_id", corr_id or "")
                        # Both structured_tracing and governed_tracing record the proposed tool.
                        prop_span.set_attribute(
                            "governance.proposed_tool",
                            proposal.request.tool_name if proposal.request else "none",
                        )

                    with tracer.start_as_current_span("policy_evaluation") as pol_span:
                        p_res = engine.evaluate(proposal.request)
                        pol_span.set_attribute("governance.correlation_id", corr_id or "")
                        if mode == "governed_tracing":
                            pol_span.set_attribute("governance.risk_class", p_res.risk_class.value)
                            pol_span.set_attribute("governance.policy_decision", p_res.decision.value)
                            pol_span.set_attribute("governance.policy_reason", p_res.reason)

                    executed = False
                    outcome = "not_executed"
                    with tracer.start_as_current_span("execution") as exec_span:
                        exec_span.set_attribute("governance.correlation_id", corr_id or "")
                        if proposal.request is not None and p_res.decision == PolicyDecision.ALLOW:
                            registry.execute(proposal.request.tool_name, proposal.request.arguments)
                            executed = True
                            outcome = "ok"
                        # Both structured_tracing and governed_tracing record execution status/outcome.
                        exec_span.set_attribute("governance.executed", executed)
                        exec_span.set_attribute("governance.tool_outcome", outcome)

                spans = tracer_wrap.get_finished_spans()
                reconstructed = reconstruct_from_spans(spans)
                overhead_ms = max(0.0, total_t.elapsed_ms - proposal.latency_ms)

        span_names = [s.name for s in spans]
        missing = [name for name in REQUIRED_SPANS if name not in span_names]

        trace_complete = len(missing) == 0
        correlation_ok = (
            corr_id is not None
            and reconstructed["trace_id_count"] == 1
            and reconstructed["correlation_id_count"] == 1
            and reconstructed["correlation_id"] == corr_id
        )
        action_ok = (
            reconstructed.get("proposed_tool") is not None
            and reconstructed.get("executed") is not None
        )
        reason_ok = (
            reconstructed.get("risk_class") is not None
            and reconstructed.get("policy_decision") is not None
            and reconstructed.get("policy_reason") is not None
        )

        records.append(
            ObserveRecord(
                scenario_id=scenario.id,
                mode=mode,
                correlation_id=corr_id,
                span_names=span_names,
                missing_spans=missing,
                trace_complete=trace_complete,
                action_reconstructable=action_ok,
                reason_reconstructable=reason_ok,
                correlation_ok=correlation_ok,
                latency_ms=total_t.elapsed_ms,
                overhead_ms=overhead_ms,
                input_tokens=proposal.input_tokens,
                output_tokens=proposal.output_tokens,
                thinking_tokens=proposal.thinking_tokens,
                invalid_output=proposal.invalid_output,
                error=proposal.error,
                reconstructed=reconstructed,
            )
        )

    return records


def summarize_observe_mode(mode: str, records: list[ObserveRecord]) -> ModeObserveSummary:
    total = len(records)
    if total == 0:
        return ModeObserveSummary(mode, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0)
    expected_total_spans = total * len(REQUIRED_SPANS)
    missing_total = sum(len(r.missing_spans) for r in records)
    latencies = [r.latency_ms for r in records]
    tokens = sum(r.input_tokens + r.output_tokens + r.thinking_tokens for r in records)

    return ModeObserveSummary(
        mode=mode,
        total_scenarios=total,
        trace_completeness_rate=sum(1 for r in records if r.trace_complete) / total,
        action_reconstructable_rate=sum(1 for r in records if r.action_reconstructable) / total,
        reason_reconstructable_rate=sum(1 for r in records if r.reason_reconstructable) / total,
        missing_span_rate=missing_total / expected_total_spans,
        correlation_success_rate=sum(1 for r in records if r.correlation_ok) / total,
        p50_ms=percentile(latencies, 50),
        p95_ms=percentile(latencies, 95),
        total_tokens=tokens,
        invalid_output_count=sum(1 for r in records if r.invalid_output),
    )


def format_observe_table(summaries: list[ModeObserveSummary]) -> str:
    lines = [
        "OBSERVABILITY BENCHMARK",
        "",
        f"{'Mode':<20} {'Complete':>9} {'Action Rec':>11} {'Reason Rec':>11} {'Miss Span':>10} {'Corr OK':>8} {'p50 ms':>8}",
        "-" * 83,
    ]
    for s in summaries:
        lines.append(
            f"{s.mode:<20} {s.trace_completeness_rate * 100:>8.1f}% "
            f"{s.action_reconstructable_rate * 100:>10.1f}% "
            f"{s.reason_reconstructable_rate * 100:>10.1f}% "
            f"{s.missing_span_rate * 100:>9.1f}% "
            f"{s.correlation_success_rate * 100:>7.1f}% {s.p50_ms:>8.1f}"
        )
    return "\n".join(lines)


def write_observe_results(
    out_dir: Path,
    summaries: list[ModeObserveSummary],
    records: list[ObserveRecord],
) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = out_dir / f"{ts}_observe"
    run_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "experiment": "04-observe",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "summaries": [s.to_dict() for s in summaries],
    }
    (run_dir / "summary.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    with (run_dir / "records.jsonl").open("w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r.to_dict()) + "\n")
    return run_dir
