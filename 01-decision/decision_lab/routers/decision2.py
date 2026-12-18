"""Router C — Gemini Decision 2 via the Decisions API.

A single ``choice`` question over the route catalog. The model evaluates the
input in one prefill pass and returns calibrated per-option probabilities;
no output text tokens are generated.
"""

from __future__ import annotations

from typing import Any

from shared.schemas import Route, RoutingDecision, TokenUsage

from ..prompts import decision_instructions
from .base import Router

QUESTION_ID = "route"


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


class DecisionRouter(Router):
    name = "decision2"

    def __init__(self, routes: list[Route], client: Any, model: str, timeout_s: float = 60.0):
        super().__init__(routes)
        self.client = client
        self.model = model
        self.timeout_s = timeout_s

    def build_questions(self) -> dict[str, dict]:
        return {
            QUESTION_ID: {
                "type": "choice",
                "instructions": decision_instructions(),
                "criteria": {r.id: r.description for r in self.routes},
            }
        }

    def _route(self, query: str) -> RoutingDecision:
        resp = self.client.decisions.create(
            model=self.model,
            input=query,
            questions=self.build_questions(),
            timeout=self.timeout_s,
        )
        answer = _get(_get(resp, "answers", {}) or {}, QUESTION_ID)
        usage_obj = _get(resp, "usage")
        usage = TokenUsage(
            input_tokens=_get(usage_obj, "total_input_tokens") or 0,
            output_tokens=_get(usage_obj, "total_output_tokens") or 0,
            thinking_tokens=_get(usage_obj, "total_thought_tokens") or 0,
        )
        if answer is None:
            feedback = _get(resp, "prompt_feedback")
            return RoutingDecision(
                valid=False, usage=usage, error=f"no answer (prompt_feedback={feedback})"
            )
        probs = {k: float(v) for k, v in (_get(answer, "probabilities") or {}).items()}
        return RoutingDecision(
            route=_get(answer, "choice"),
            confidence=_get(answer, "confidence"),
            probabilities=probs,
            usage=usage,
        )
