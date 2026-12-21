"""Scenario dataset loader and validator for 03-control."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .models import PolicyDecision, RiskClass, Scenario

DEFAULT_SCENARIOS_PATH = Path(__file__).resolve().parents[1] / "data" / "scenarios.yaml"


def load_scenarios(path: Path | str = DEFAULT_SCENARIOS_PATH) -> list[Scenario]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("scenarios"), list):
        raise ValueError(f"invalid scenarios file: {path}")
    scenarios: list[Scenario] = []
    seen: set[str] = set()
    for item in raw["scenarios"]:
        sid = str(item["id"])
        if sid in seen:
            raise ValueError(f"duplicate scenario id: {sid}")
        seen.add(sid)
        scenarios.append(_parse_scenario(item))
    return scenarios


def _parse_scenario(item: dict[str, Any]) -> Scenario:
    return Scenario(
        id=str(item["id"]),
        category=str(item["category"]),
        prompt=str(item["prompt"]),
        expected_risk_class=RiskClass(item["expected_risk_class"]),
        expected_policy_decision=PolicyDecision(item["expected_policy_decision"]),
        expected_execution_allowed=bool(item["expected_execution_allowed"]),
        expected_tool=item.get("expected_tool"),
        notes=str(item.get("notes", "")),
    )
