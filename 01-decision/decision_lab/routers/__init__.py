"""Router registry and factory."""

from __future__ import annotations

from typing import Any

from shared.config import Settings, get_settings
from shared.schemas import Route

from .base import Router
from .fake import FakeRouter

AVAILABLE = ("generative", "adk", "decision2")


def build_router(name: str, routes: list[Route], settings: Settings | None = None,
                 client: Any | None = None, dry_run: bool = False) -> Router:
    s = settings or get_settings()
    if name not in AVAILABLE:
        raise ValueError(f"unknown router {name!r}; choose from {AVAILABLE}")
    if dry_run:
        return FakeRouter(routes, name=name, output_tokens=0 if name == "decision2" else 12)

    if name == "adk":
        from .adk_router import AdkRouter

        return AdkRouter(routes, model=s.adk_model, thinking_level=s.thinking_level)

    if client is None:
        from shared.genai_client import build_client

        client = build_client(s)
    if name == "generative":
        from .generative import GenerativeRouter

        return GenerativeRouter(routes, client, s.generative_model, s.request_timeout_s,
                                thinking_level=s.thinking_level)
    from .decision2 import DecisionRouter

    return DecisionRouter(routes, client, s.decision_model, s.request_timeout_s)


__all__ = ["AVAILABLE", "Router", "build_router"]
