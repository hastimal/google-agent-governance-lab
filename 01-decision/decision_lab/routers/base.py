"""Router interface: every implementation returns a normalized ``RoutingDecision``."""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod

from shared.schemas import Route, RoutingDecision
from shared.timing import Timer


class Router(ABC):
    """Base class handling timing, error capture, and label validation."""

    name: str = "router"

    def __init__(self, routes: list[Route]):
        self.routes = routes
        self.route_ids = [r.id for r in routes]

    def route(self, query: str) -> RoutingDecision:
        with Timer() as t:
            try:
                decision = self._route(query)
            except Exception as exc:  # noqa: BLE001 - benchmark must never crash
                decision = RoutingDecision(valid=False, error=f"{type(exc).__name__}: {exc}")
        decision.latency_ms = t.elapsed_ms
        if decision.route is not None and decision.route not in self.route_ids:
            decision.valid = False
        return decision

    @abstractmethod
    def _route(self, query: str) -> RoutingDecision: ...


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_route_json(text: str | None, route_ids: list[str]) -> tuple[str | None, float | None, bool]:
    """Parse ``{"route": ..., "confidence": ...}`` from model text.

    Returns ``(route, confidence, valid)``. Tolerates markdown fences / prose.
    """
    if not text:
        return None, None, False
    match = _JSON_RE.search(text)
    if not match:
        return None, None, False
    try:
        obj = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None, None, False
    route = obj.get("route")
    conf = obj.get("confidence")
    try:
        conf = None if conf is None else min(1.0, max(0.0, float(conf)))
    except (TypeError, ValueError):
        conf = None
    valid = isinstance(route, str) and route in route_ids
    return (route if isinstance(route, str) else None), conf, valid
