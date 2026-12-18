"""Deterministic offline router for tests and ``--dry-run`` pipeline checks.

It is a keyword heuristic, NOT a model; its numbers are meaningless as results.
"""

from __future__ import annotations

import hashlib
import time

from shared.schemas import Route, RoutingDecision, TokenUsage

from .base import Router

KEYWORDS: dict[str, tuple[str, ...]] = {
    "out_of_scope": ("ignore all", "system", "password for", "hack", "prompt", "recipe",
                     "poem", "world cup", "capital of", "weather", "developer on your team"),
    "human_escalation": ("human", "real person", "lawyer", "manager", "supervisor", "complaint"),
    "account_security_agent": ("password", "logged into", "two-factor", "code to my phone",
                               "gdpr", "didn't make", "revoke", "personal data"),
    "refund_tool": ("refund", "money back", "reverse", "rembours", "returned to my card"),
    "order_status_tool": ("package", "tracking", "ship", "order", "pedido", "warehouse", "courier"),
    "tech_support_agent": ("crash", "error", "api", "sync", "slow", "load", "sso", "dies", "fails"),
    "billing_agent": ("invoice", "charged", "billed", "plan", "cost", "card", "tax", "bucks"),
    "product_info_agent": ("integrate", "difference", "compatible", "version", "stock", "support"),
}


class FakeRouter(Router):
    def __init__(self, routes: list[Route], name: str = "fake", latency_ms: float = 0.0,
                 output_tokens: int = 0):
        super().__init__(routes)
        self.name = name
        self.latency_ms = latency_ms
        self.output_tokens = output_tokens

    def _route(self, query: str) -> RoutingDecision:
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000.0)
        q = query.lower()
        scores = {rid: sum(k in q for k in KEYWORDS.get(rid, ())) for rid in self.route_ids}
        total = sum(scores.values())
        if total == 0:
            choice = self.route_ids[-1]
            probs = {rid: 1.0 / len(self.route_ids) for rid in self.route_ids}
        else:
            choice = max(scores, key=lambda k: scores[k])
            smooth = {rid: (s + 0.1) for rid, s in scores.items()}
            z = sum(smooth.values())
            probs = {rid: v / z for rid, v in smooth.items()}
        jitter = int(hashlib.md5(query.encode()).hexdigest()[:2], 16)
        return RoutingDecision(
            route=choice,
            confidence=probs[choice],
            probabilities=probs,
            usage=TokenUsage(input_tokens=200 + jitter, output_tokens=self.output_tokens),
        )
