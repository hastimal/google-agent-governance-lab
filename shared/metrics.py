"""Pure-Python evaluation metrics (no numpy dependency)."""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Iterable, Sequence

from shared.schemas import CaseResult


def percentile(values: Sequence[float], pct: float) -> float | None:
    """Linear-interpolated percentile (same as numpy's default)."""
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * pct / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return s[int(k)]
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def latency_stats(values: Sequence[float]) -> dict[str, float | None]:
    return {
        "mean_ms": sum(values) / len(values) if values else None,
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "p99_ms": percentile(values, 99),
        "min_ms": min(values) if values else None,
        "max_ms": max(values) if values else None,
    }


def confusion_matrix(pairs: Iterable[tuple[str, str | None]]) -> dict[str, dict[str, int]]:
    cm: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for expected, predicted in pairs:
        cm[expected][predicted or "<none>"] += 1
    return {k: dict(v) for k, v in cm.items()}


def macro_f1(pairs: Sequence[tuple[str, str | None]]) -> float:
    labels = {e for e, _ in pairs}
    if not labels:
        return 0.0
    scores = []
    for label in labels:
        tp = sum(1 for e, p in pairs if e == label and p == label)
        fp = sum(1 for e, p in pairs if e != label and p == label)
        fn = sum(1 for e, p in pairs if e == label and p != label)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        scores.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return sum(scores) / len(scores)


def expected_calibration_error(
    confidences: Sequence[float], correct: Sequence[bool], bins: int = 10
) -> float | None:
    """ECE with equal-width bins over top-1 confidence."""
    if not confidences:
        return None
    n = len(confidences)
    ece = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        idx = [i for i, c in enumerate(confidences) if (lo < c <= hi) or (b == 0 and c == 0)]
        if not idx:
            continue
        acc = sum(correct[i] for i in idx) / len(idx)
        conf = sum(confidences[i] for i in idx) / len(idx)
        ece += len(idx) / n * abs(acc - conf)
    return ece


def brier_score(confidences: Sequence[float], correct: Sequence[bool]) -> float | None:
    """Top-label Brier score: mean (confidence - 1[correct])^2."""
    if not confidences:
        return None
    return sum((c - float(y)) ** 2 for c, y in zip(confidences, correct)) / len(confidences)


def summarize(results: Sequence[CaseResult]) -> dict:
    """Aggregate per-case results for a single router."""
    n = len(results)
    pairs = [(r.expected_route, r.predicted_route) for r in results]
    ok = [r for r in results if r.error is None]
    lat = [r.latency_ms for r in ok]
    with_conf = [r for r in ok if r.confidence is not None]
    confs = [r.confidence for r in with_conf]  # type: ignore[misc]
    corr = [r.correct for r in with_conf]

    by_cat: dict[str, list[CaseResult]] = defaultdict(list)
    for r in results:
        by_cat[r.category].append(r)

    return {
        "n": n,
        "accuracy": sum(r.correct for r in results) / n if n else 0.0,
        "macro_f1": macro_f1(pairs),
        "errors": sum(r.error is not None for r in results),
        "invalid_outputs": sum(not r.valid for r in results),
        "latency": latency_stats(lat),
        "tokens": {
            "input_total": sum(r.input_tokens for r in results),
            "output_total": sum(r.output_tokens for r in results),
            "thinking_total": sum(r.thinking_tokens for r in results),
            "input_mean": sum(r.input_tokens for r in results) / n if n else 0.0,
            "output_mean": sum(r.output_tokens for r in results) / n if n else 0.0,
            "thinking_mean": sum(r.thinking_tokens for r in results) / n if n else 0.0,
        },
        "confidence": {
            "mean": sum(confs) / len(confs) if confs else None,
            "mean_when_correct": _mean([r.confidence for r in with_conf if r.correct]),
            "mean_when_wrong": _mean([r.confidence for r in with_conf if not r.correct]),
            "ece": expected_calibration_error(confs, corr),
            "brier": brier_score(confs, corr),
        },
        "accuracy_by_category": {
            k: sum(r.correct for r in v) / len(v) for k, v in sorted(by_cat.items())
        },
        "confusion_matrix": confusion_matrix(pairs),
    }


def estimate_cost_usd(
    input_tokens: int, output_tokens: int, price_in_per_m: float, price_out_per_m: float
) -> float:
    return input_tokens / 1e6 * price_in_per_m + output_tokens / 1e6 * price_out_per_m


def _mean(xs: list) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None
