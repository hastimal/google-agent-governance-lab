import math

import pytest

from shared import metrics
from shared.schemas import CaseResult, TokenUsage


def _r(expected, predicted, conf=None, cat="clear", lat=10.0, err=None, valid=True):
    return CaseResult(router="x", case_id=f"{expected}-{predicted}-{lat}", repeat=0, category=cat,
                      query="q", expected_route=expected, predicted_route=predicted,
                      correct=expected == predicted, confidence=conf, latency_ms=lat,
                      input_tokens=100, output_tokens=5, thinking_tokens=0, valid=valid, error=err)


def test_percentile_matches_linear_interpolation():
    vals = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert metrics.percentile(vals, 50) == pytest.approx(5.5)
    assert metrics.percentile(vals, 95) == pytest.approx(9.55)
    assert metrics.percentile([], 50) is None
    assert metrics.percentile([7], 99) == 7


def test_macro_f1_perfect_and_partial():
    assert metrics.macro_f1([("a", "a"), ("b", "b")]) == 1.0
    f1 = metrics.macro_f1([("a", "a"), ("a", "b"), ("b", "b")])
    # a: P=1 R=.5 F=.667 ; b: P=.5 R=1 F=.667
    assert f1 == pytest.approx(2 / 3)


def test_calibration_perfect_is_zero():
    assert metrics.expected_calibration_error([1.0, 1.0], [True, True]) == pytest.approx(0)
    assert metrics.brier_score([1.0, 0.0], [True, False]) == 0
    assert metrics.expected_calibration_error([0.9] * 10, [True] * 5 + [False] * 5) == pytest.approx(0.4)


def test_confusion_matrix_handles_none():
    cm = metrics.confusion_matrix([("a", "a"), ("a", None)])
    assert cm == {"a": {"a": 1, "<none>": 1}}


def test_summarize_excludes_errors_from_latency():
    res = [_r("a", "a", 0.9, lat=10), _r("a", "b", 0.6, cat="ambiguous", lat=20),
           _r("b", None, None, lat=999, err="boom", valid=False)]
    s = metrics.summarize(res)
    assert s["n"] == 3
    assert s["accuracy"] == pytest.approx(1 / 3)
    assert s["errors"] == 1 and s["invalid_outputs"] == 1
    assert s["latency"]["max_ms"] == 20
    assert s["accuracy_by_category"] == {"ambiguous": 0.0, "clear": 0.5}
    assert s["confidence"]["mean_when_correct"] == pytest.approx(0.9)
    assert s["tokens"]["input_total"] == 300


def test_token_usage_add_and_cost():
    u = TokenUsage(input_tokens=1, output_tokens=2) + TokenUsage(input_tokens=3, thinking_tokens=4)
    assert (u.input_tokens, u.output_tokens, u.thinking_tokens, u.total_tokens) == (4, 2, 4, 10)
    assert math.isclose(metrics.estimate_cost_usd(1_000_000, 1_000_000, 0.3, 2.5), 2.8)
