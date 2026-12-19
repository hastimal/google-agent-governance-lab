"""Experiment runner: modes × scenarios -> summaries + per-step records."""

from __future__ import annotations

import csv
import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from shared import results

from .agent import CostAgent, RunResult
from .config import CostSettings
from .ledger import Ledger
from .scenarios import Scenario
from .transports import Transport, build_transport

STEP_FIELDS = [
    "mode", "scenario", "step", "status", "tool", "tool_status", "input_tokens",
    "output_tokens", "thinking_tokens", "step_tokens", "cumulative_tokens", "latency_ms",
    "transport_retries", "tool_retry", "http_status", "enforced_by", "error",
    "enforcement_mode", "budget_tokens", "tokens_consumed", "budget_remaining",
    "blocked_by_budget", "native_token_policy_available",
]


def effective_budget(scenario: Scenario, cfg: CostSettings) -> int:
    return cfg.budget_override or scenario.budget_tokens


def enforcement_label(transport: Transport, cfg: CostSettings) -> str | None:
    """native | lab | simulator for governed runs; None for ungoverned."""
    from .transports.fake import SimulatedBudgetTransport

    if not transport.governed:
        return None
    if isinstance(transport, SimulatedBudgetTransport):
        return "simulator"
    return cfg.enforcement_mode


def run_one(scenario: Scenario, mode: str, transport: Transport, cfg: CostSettings,
            on_step: Callable | None = None) -> RunResult:
    b = cfg.base
    budget = effective_budget(scenario, cfg)
    enf = enforcement_label(transport, cfg)
    ledger = Ledger(budget_tokens=budget if transport.governed else None,
                    alert_pct=cfg.alert_pct, price_in_per_m=b.price_generative_input,
                    price_out_per_m=b.price_generative_output, enforcement_mode=enf,
                    native_token_policy_available=cfg.native_token_policy_available)
    agent = CostAgent(transport, ledger, cfg.max_steps, cfg.max_tokens_safety, on_step)
    result = agent.run(scenario, mode)
    # Google token-group attribution only exists with native policies (or the simulator
    # that models them). Lab mode never claims a Google token group.
    result.token_group = scenario.token_group if enf in ("native", "simulator") else None
    return result


def run_matrix(scenarios: Sequence[Scenario], modes: Sequence[str], cfg: CostSettings, *,
               dry_run: bool = False, out_dir: str | Path | None = None,
               transport_factory: Callable[[str], Transport] | None = None,
               on_start: Callable | None = None, on_step: Callable | None = None,
               on_done: Callable | None = None) -> dict:
    """Each (mode, scenario) run gets a FRESH transport. For live governed mode the
    gateway pool is shared server-side and may carry consumption across runs —
    see README "Budget pool semantics"."""
    runs: list[RunResult] = []
    for mode in modes:
        for sc in scenarios:
            transport = (transport_factory(mode) if transport_factory
                         else build_transport(mode, cfg, dry_run=dry_run,
                                              token_group=sc.token_group,
                                              budget_tokens=effective_budget(sc, cfg)))
            if on_start:
                on_start(mode, sc, transport)
            r = run_one(sc, mode, transport, cfg, on_step)
            runs.append(r)
            if on_done:
                on_done(r)

    report = {
        "experiment": "02-cost",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "budget_enforcement": ("simulator" if dry_run else cfg.governed_enforcer),
        "enforcement_mode": "simulator" if dry_run else cfg.enforcement_mode,
        "native_token_policy_available": cfg.native_token_policy_available,
        "environment": {
            "python": platform.python_version(),
            "model": cfg.model,
            "thinking_level": cfg.thinking_level or "model-default",
            "location": cfg.base.location,
            "enterprise": cfg.base.use_enterprise,
            "gateway_mode": cfg.gateway_mode,
            "gateway_region": cfg.gateway_region or None,
            "gateway_url_set": bool(cfg.gateway_url),
        },
        "limits": {
            "budget_override": cfg.budget_override,
            "scenario_budgets": {sc.name: effective_budget(sc, cfg) for sc in scenarios},
            "token_groups": {sc.name: sc.token_group for sc in scenarios},
            "token_group_header": cfg.token_group_header,
            "alert_pct": cfg.alert_pct,
            "lab_max_steps": cfg.max_steps,
            "lab_max_tokens_safety": cfg.max_tokens_safety,
        },
        "pricing_usd_per_m": {
            "input": cfg.base.price_generative_input,
            "output_and_thinking": cfg.base.price_generative_output,
            "provisional": True,
        },
        "runs": [r.summary() for r in runs],
    }
    if out_dir is not None:
        d = results.run_dir(out_dir, "dry-run" if dry_run else "live")
        results.write_json(d / "summary.json", report)
        _write_summary_csv(d / "summary.csv", report["runs"])
        _write_steps(d, runs)
        report["output_dir"] = str(d)
    report["_runs"] = runs
    return report


def _write_summary_csv(path: Path, rows: list[dict]) -> None:
    flat = []
    for r in rows:
        r = dict(r)
        lat = r.pop("latency")
        r.update({f"latency_{k}": (round(v, 2) if v is not None else None) for k, v in lat.items()})
        r["est_cost_usd"] = round(r["est_cost_usd"], 6)
        flat.append(r)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(flat[0]))
        w.writeheader()
        w.writerows(flat)


def _write_steps(d: Path, runs: list[RunResult]) -> None:
    with (d / "steps.csv").open("w", newline="", encoding="utf-8") as fh, \
            (d / "steps.jsonl").open("w", encoding="utf-8") as jf:
        w = csv.DictWriter(fh, fieldnames=STEP_FIELDS)
        w.writeheader()
        for r in runs:
            for s in r.ledger.steps:
                row = {"mode": r.mode, "scenario": r.scenario, **s.to_dict(),
                       "native_token_policy_available": r.ledger.native_token_policy_available}
                w.writerow({k: row.get(k) for k in STEP_FIELDS})
                jf.write(json.dumps(row) + "\n")
