"""Offline transports: deterministic token counts + a local budget simulator.

``FakeTransport`` imitates a model whose input tokens grow with context.
``SimulatedBudgetTransport`` imitates gateway TokenBudgetPolicy semantics for
tests and ``--dry-run`` only; live governed results never use it.
"""

from __future__ import annotations

import json

from shared.schemas import TokenUsage
from shared.timing import Timer

from .base import BLOCKED, OK, LLMCall, Transport

CHARS_PER_TOKEN = 4


class FakeTransport(Transport):
    name = "fake"

    def __init__(self, output_tokens: int = 30, thinking_tokens: int = 40,
                 fail_first: int = 0, fail_status: int = 503):
        self.output_tokens = output_tokens
        self.thinking_tokens = thinking_tokens
        self.fail_first = fail_first  # transient failures to exercise transport retries
        self.fail_status = fail_status
        self.calls = 0

    def generate(self, system: str, prompt: str) -> LLMCall:
        with Timer() as t:
            self.calls += 1
            retries = 0
            while self.fail_first > 0:
                self.fail_first -= 1
                retries += 1
            usage = TokenUsage(
                input_tokens=(len(system) + len(prompt)) // CHARS_PER_TOKEN,
                output_tokens=self.output_tokens,
                thinking_tokens=self.thinking_tokens,
            )
            text = json.dumps({"thought": "fake", "action": "call_tool"})
        return LLMCall(status=OK, text=text, usage=usage, latency_ms=t.elapsed_ms,
                       http_status=200, retries=retries)


class SimulatedBudgetTransport(Transport):
    """Wraps a transport with a token pool, like a gateway TokenBudgetPolicy.

    Semantics (mirrors pre-request enforcement): a request is forwarded while
    consumed < budget; the request that crosses the line is allowed (its size
    is unknown until it completes); every later request gets a 429.
    """

    governed = True

    def __init__(self, inner: Transport, budget_tokens: int):
        self.inner = inner
        self.budget_tokens = budget_tokens
        self.consumed = 0
        self.name = f"simulated_budget({inner.name})"

    def generate(self, system: str, prompt: str) -> LLMCall:
        if self.consumed >= self.budget_tokens:
            return LLMCall(status=BLOCKED, http_status=429, enforced_by="simulator",
                           error=f"token budget exhausted ({self.consumed}/{self.budget_tokens})")
        call = self.inner.generate(system, prompt)
        if call.status == OK:
            self.consumed += call.usage.total_tokens
        return call
