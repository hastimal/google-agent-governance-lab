"""Persist benchmark outputs as JSON (summary) and CSV (per-case rows)."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from shared.schemas import CaseResult

CSV_FIELDS = [
    "router", "case_id", "repeat", "category", "expected_route", "predicted_route",
    "correct", "confidence", "latency_ms", "input_tokens", "output_tokens",
    "thinking_tokens", "valid", "error", "query", "probabilities",
]


def run_dir(base: str | Path, label: str = "run") -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(base) / f"{ts}_{label}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_cases_csv(path: str | Path, results: Sequence[CaseResult]) -> Path:
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        w.writeheader()
        for r in results:
            row = r.model_dump()
            row["probabilities"] = json.dumps(row["probabilities"], sort_keys=True)
            w.writerow({k: row.get(k) for k in CSV_FIELDS})
    return path


def write_cases_jsonl(path: str | Path, results: Sequence[CaseResult]) -> Path:
    path = Path(path)
    with path.open("w", encoding="utf-8") as fh:
        for r in results:
            fh.write(r.model_dump_json() + "\n")
    return path


def write_json(path: str | Path, payload: Any) -> Path:
    path = Path(path)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False, default=str), encoding="utf-8")
    return path


def write_summary_csv(path: str | Path, summaries: dict[str, dict]) -> Path:
    """Flat, one-row-per-router comparison table."""
    path = Path(path)
    fields = [
        "router", "n", "accuracy", "macro_f1", "errors", "invalid_outputs",
        "latency_p50_ms", "latency_p95_ms", "latency_mean_ms",
        "input_tokens_mean", "output_tokens_mean", "thinking_tokens_mean",
        "confidence_mean", "ece", "brier", "est_cost_usd",
    ]
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for name, s in summaries.items():
            w.writerow({
                "router": name,
                "n": s["n"],
                "accuracy": round(s["accuracy"], 4),
                "macro_f1": round(s["macro_f1"], 4),
                "errors": s["errors"],
                "invalid_outputs": s["invalid_outputs"],
                "latency_p50_ms": _r(s["latency"]["p50_ms"]),
                "latency_p95_ms": _r(s["latency"]["p95_ms"]),
                "latency_mean_ms": _r(s["latency"]["mean_ms"]),
                "input_tokens_mean": _r(s["tokens"]["input_mean"]),
                "output_tokens_mean": _r(s["tokens"]["output_mean"]),
                "thinking_tokens_mean": _r(s["tokens"]["thinking_mean"]),
                "confidence_mean": _r(s["confidence"]["mean"], 4),
                "ece": _r(s["confidence"]["ece"], 4),
                "brier": _r(s["confidence"]["brier"], 4),
                "est_cost_usd": _r(s.get("est_cost_usd"), 6),
            })
    return path


def _r(v: float | None, nd: int = 2) -> float | None:
    return None if v is None else round(v, nd)
