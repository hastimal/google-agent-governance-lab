"""Benchmark runner: evaluate N routers over a shared dataset."""

from __future__ import annotations

import logging
import platform
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from shared import metrics, results
from shared.config import Settings, get_settings
from shared.schemas import CaseResult, EvalCase

from .routers import Router

log = logging.getLogger(__name__)


def evaluate_router(router: Router, cases: Sequence[EvalCase], repeats: int = 1,
                    concurrency: int = 1, warmup: int = 0,
                    on_result: Callable[[CaseResult], None] | None = None) -> list[CaseResult]:
    """Run ``router`` on every case ``repeats`` times. Order of results is stable."""
    for c in list(cases)[:warmup]:  # warm connections / caches; not recorded
        router.route(c.query)

    jobs = [(rep, c) for rep in range(repeats) for c in cases]

    def _one(job: tuple[int, EvalCase]) -> CaseResult:
        rep, case = job
        d = router.route(case.query)
        r = CaseResult(
            router=router.name, case_id=case.id, repeat=rep, category=case.category,
            query=case.query, expected_route=case.expected_route,
            predicted_route=d.route, correct=d.route == case.expected_route and d.valid,
            confidence=d.confidence, latency_ms=round(d.latency_ms, 3),
            input_tokens=d.usage.input_tokens, output_tokens=d.usage.output_tokens,
            thinking_tokens=d.usage.thinking_tokens, valid=d.valid, error=d.error,
            probabilities=d.probabilities,
        )
        if on_result:
            on_result(r)
        return r

    if concurrency <= 1:
        return [_one(j) for j in jobs]
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        return list(pool.map(_one, jobs))


def cost_for(router_name: str, summary: dict, s: Settings) -> float:
    tok = summary["tokens"]
    if router_name == "decision2":
        return metrics.estimate_cost_usd(tok["input_total"], 0, s.price_decision_input, 0)
    # thinking tokens are billed as output for Gemini Flash models
    return metrics.estimate_cost_usd(
        tok["input_total"], tok["output_total"] + tok["thinking_total"],
        s.price_generative_input, s.price_generative_output,
    )


def run_benchmark(routers: Sequence[Router], cases: Sequence[EvalCase], *, repeats: int = 1,
                  concurrency: int = 1, warmup: int = 0, out_dir: str | Path | None = None,
                  settings: Settings | None = None, dataset_path: str = "",
                  dry_run: bool = False,
                  on_result: Callable[[CaseResult], None] | None = None) -> dict:
    s = settings or get_settings()
    all_results: list[CaseResult] = []
    summaries: dict[str, dict] = {}
    for router in routers:
        log.info("running router=%s cases=%d repeats=%d", router.name, len(cases), repeats)
        res = evaluate_router(router, cases, repeats, concurrency, warmup, on_result)
        all_results.extend(res)
        summ = metrics.summarize(res)
        summ["est_cost_usd"] = cost_for(router.name, summ, s)
        summ["model"] = getattr(router, "model", None)
        summaries[router.name] = summ

    report = {
        "experiment": "01-decision",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "dataset": dataset_path,
        "n_cases": len(cases),
        "repeats": repeats,
        "concurrency": concurrency,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "enterprise": s.use_enterprise,
            "location": s.location,
            "generative_model": s.generative_model,
            "adk_model": s.adk_model,
            "decision_model": s.decision_model,
            "thinking_level": s.thinking_level or "model-default",
        },
        "pricing_usd_per_m": {
            "generative_input": s.price_generative_input,
            "generative_output": s.price_generative_output,
            "decision_input": s.price_decision_input,
        },
        "summaries": summaries,
    }

    if out_dir is not None:
        d = results.run_dir(out_dir, "dry-run" if dry_run else "live")
        results.write_json(d / "summary.json", report)
        results.write_summary_csv(d / "summary.csv", summaries)
        results.write_cases_csv(d / "cases.csv", all_results)
        results.write_cases_jsonl(d / "cases.jsonl", all_results)
        report["output_dir"] = str(d)
    report["_results"] = all_results
    return report
