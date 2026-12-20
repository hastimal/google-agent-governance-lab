"""Lab-side token budget controller (enforcement mode ``lab``).

Used ONLY when ``COST_LAB_ENFORCEMENT_MODE=lab``: Google's Preview Token Management API
(TokenAggregationPolicy / TokenBudgetPolicy) is unavailable to the project, so the budget is
enforced in the workload/application layer while the network path still goes through
GKE ambient egress -> Secure Web Proxy -> self-managed Agent Gateway -> Gemini.

This is NOT a Google policy and must never be reported as Agent Gateway enforcement:
blocked calls carry ``enforced_by="lab_budget_controller"``.
"""

from __future__ import annotations

from .base import BLOCKED, OK, LLMCall, Transport

LAB_ENFORCER = "lab_budget_controller"


class LabBudgetController(Transport):
    """Pre-request token pool check using ACTUAL Gemini usage from each response.

    Semantics: a request is sent while consumed < budget (the request that crosses the
    line is allowed, since its size is unknown until it completes); every later request is
    stopped locally with a synthetic HTTP-429-equivalent result and never reaches Gemini.
    """

    governed = True

    def __init__(self, inner: Transport, budget_tokens: int):
        if budget_tokens <= 0:
            raise ValueError("budget_tokens must be positive")
        self.inner = inner
        self.budget_tokens = budget_tokens
        self.consumed = 0
        self.name = f"lab_budget_controller({inner.name})"

    @property
    def remaining(self) -> int:
        return max(0, self.budget_tokens - self.consumed)

    def generate(self, system: str, prompt: str) -> LLMCall:
        if self.consumed >= self.budget_tokens:
            return LLMCall(
                status=BLOCKED, http_status=429, enforced_by=LAB_ENFORCER,
                error=(f"LAB budget controller: token pool exhausted "
                       f"({self.consumed}/{self.budget_tokens}); synthetic 429, "
                       "not a Google Agent Gateway response"),
            )
        call = self.inner.generate(system, prompt)
        if call.status == OK:
            # input + output + thinking, as reported by Gemini usage_metadata
            self.consumed += call.usage.total_tokens
        return call
