"""Loading and validation for route catalogs and JSONL evaluation datasets."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from shared.schemas import EvalCase, Route


class DatasetError(ValueError):
    pass


def load_routes(path: str | Path) -> list[Route]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    routes = [Route(**r) for r in data.get("routes", [])]
    ids = [r.id for r in routes]
    if len(ids) < 2:
        raise DatasetError("a route catalog needs at least 2 routes")
    if len(ids) != len(set(ids)):
        raise DatasetError(f"duplicate route ids in {path}")
    return routes


def load_cases(path: str | Path) -> list[EvalCase]:
    cases: list[EvalCase] = []
    for lineno, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            cases.append(EvalCase(**json.loads(line)))
        except Exception as exc:  # noqa: BLE001
            raise DatasetError(f"{path}:{lineno}: {exc}") from exc
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise DatasetError(f"duplicate case ids in {path}")
    return cases


def validate(cases: list[EvalCase], routes: list[Route]) -> None:
    """Ensure every expected label exists in the route catalog."""
    known = {r.id for r in routes}
    bad = sorted({c.expected_route for c in cases} - known)
    if bad:
        raise DatasetError(f"unknown expected_route labels: {bad}")
