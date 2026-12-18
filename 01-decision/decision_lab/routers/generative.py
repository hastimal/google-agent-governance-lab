"""Router A — direct Gemini structured-output call (the "normal LLM decision call")."""

from __future__ import annotations

from typing import Any

from shared.schemas import Route, RoutingDecision, TokenUsage

from ..prompts import generative_system_prompt
from .base import Router, parse_route_json


def usage_from_generate(resp: Any) -> TokenUsage:
    um = getattr(resp, "usage_metadata", None)
    if um is None:
        return TokenUsage()
    return TokenUsage(
        input_tokens=getattr(um, "prompt_token_count", None) or 0,
        output_tokens=getattr(um, "candidates_token_count", None) or 0,
        thinking_tokens=getattr(um, "thoughts_token_count", None) or 0,
    )


VALID_THINKING_LEVELS = ("MINIMAL", "LOW", "MEDIUM", "HIGH")


def thinking_config(level: str | None) -> Any:
    """Return a ``types.ThinkingConfig`` for ``level`` or ``None`` for model default.

    Shared by the direct (A) and ADK (B) routers so both run with identical settings.
    """
    if not level:
        return None
    level = level.strip().upper()
    if level not in VALID_THINKING_LEVELS:
        raise ValueError(f"invalid thinking level {level!r}; use one of {VALID_THINKING_LEVELS}")
    from google.genai import types

    return types.ThinkingConfig(thinking_level=level)


class GenerativeRouter(Router):
    name = "generative"

    def __init__(self, routes: list[Route], client: Any, model: str, timeout_s: float = 60.0,
                 thinking_level: str | None = None):
        super().__init__(routes)
        self.client = client
        self.model = model
        self.timeout_s = timeout_s
        self.thinking_level = thinking_level or None
        self._thinking = thinking_config(thinking_level)
        self.system_prompt = generative_system_prompt(routes)

    def _config(self) -> Any:
        from google.genai import types

        return types.GenerateContentConfig(
            system_instruction=self.system_prompt,
            temperature=0.0,
            thinking_config=self._thinking,
            response_mime_type="application/json",
            response_schema={
                "type": "OBJECT",
                "properties": {
                    "route": {"type": "STRING", "enum": self.route_ids},
                    "confidence": {"type": "NUMBER"},
                },
                "required": ["route", "confidence"],
            },
            http_options=types.HttpOptions(timeout=int(self.timeout_s * 1000)),
        )

    def _route(self, query: str) -> RoutingDecision:
        resp = self.client.models.generate_content(
            model=self.model, contents=query, config=self._config()
        )
        route, conf, valid = parse_route_json(getattr(resp, "text", None), self.route_ids)
        return RoutingDecision(
            route=route, confidence=conf, valid=valid, usage=usage_from_generate(resp)
        )
