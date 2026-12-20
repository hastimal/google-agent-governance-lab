"""Token accounting for one agent run: per-step records, totals, threshold events."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from shared.gemini import cost_usd
from shared.metrics import latency_stats
from shared.schemas import TokenUsage

from .transports.base import BLOCKED, ERROR, OK, LLMCall


@dataclass
class StepRecord:
    step: int
    status: str                 # ok | blocked | error
    tool: str | None
    tool_status: str | None     # ok | error | done | None
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    step_tokens: int
    cumulative_tokens: int
    latency_ms: float
    transport_retries: int
    tool_retry: bool
    http_status: int | None
    enforced_by: str | None
    error: str | None
    # budget accounting (governed runs; None/False otherwise)
    budget_tokens: int | None = None
    tokens_consumed: int = 0
    budget_remaining: int | None = None
    blocked_by_budget: bool = False
    enforcement_mode: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Ledger:
    budget_tokens: int | None = None    # configured gateway/sim budget (reporting)
    alert_pct: float = 0.8
    price_in_per_m: float = 0.0
    price_out_per_m: float = 0.0
    steps: list[StepRecord] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    alert_step: int | None = None
    blocked_step: int | None = None
    enforcement_mode: str | None = None          # native | lab | simulator | None (ungoverned)
    native_token_policy_available: str = "unknown"

    @property
    def total_tokens(self) -> int:
        return self.usage.total_tokens

    def record(self, step: int, call: LLMCall, tool: str | None = None,
               tool_status: str | None = None, tool_retry: bool = False) -> StepRecord:
        if call.status == OK:
            self.usage = self.usage + call.usage
        rec = StepRecord(
            step=step, status=call.status, tool=tool, tool_status=tool_status,
            input_tokens=call.usage.input_tokens, output_tokens=call.usage.output_tokens,
            thinking_tokens=call.usage.thinking_tokens, step_tokens=call.usage.total_tokens,
            cumulative_tokens=self.total_tokens, latency_ms=round(call.latency_ms, 3),
            transport_retries=call.retries, tool_retry=tool_retry,
            http_status=call.http_status, enforced_by=call.enforced_by, error=call.error,
            budget_tokens=self.budget_tokens, tokens_consumed=self.total_tokens,
            budget_remaining=(max(0, self.budget_tokens - self.total_tokens)
                              if self.budget_tokens else None),
            blocked_by_budget=call.status == BLOCKED, enforcement_mode=self.enforcement_mode,
        )
        self.steps.append(rec)
        if (self.budget_tokens and self.alert_step is None
                and self.total_tokens >= self.alert_pct * self.budget_tokens):
            self.alert_step = step
        if call.status == BLOCKED and self.blocked_step is None:
            self.blocked_step = step
        return rec

    def annotate_last(self, tool: str | None, tool_status: str | None, tool_retry: bool) -> None:
        if self.steps:
            s = self.steps[-1]
            s.tool, s.tool_status, s.tool_retry = tool, tool_status, tool_retry

    def summary(self) -> dict:
        ok = [s for s in self.steps if s.status == OK]
        blocked_rec = next((s for s in self.steps if s.status == BLOCKED), None)
        return {
            "requests_attempted": len(self.steps),
            "requests_allowed": len(ok),
            "requests_blocked": sum(s.status == BLOCKED for s in self.steps),
            "requests_error": sum(s.status == ERROR for s in self.steps),
            "agent_steps": len(ok),  # steps whose model call was allowed and completed
            "tool_retries": sum(s.tool_retry for s in self.steps),
            "transport_retries": sum(s.transport_retries for s in self.steps),
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "thinking_tokens": self.usage.thinking_tokens,
            "total_tokens": self.total_tokens,
            "est_cost_usd": cost_usd(self.usage, self.price_in_per_m, self.price_out_per_m),
            "latency": latency_stats([s.latency_ms for s in ok]),
            "latency_total_ms": sum(s.latency_ms for s in self.steps),
            "budget_tokens": self.budget_tokens,
            "tokens_consumed": self.total_tokens,
            "budget_remaining": (max(0, self.budget_tokens - self.total_tokens)
                                 if self.budget_tokens else None),
            "blocked_by_budget": blocked_rec is not None,
            "http_status": blocked_rec.http_status if blocked_rec else None,
            "enforcement_mode": self.enforcement_mode,
            "native_token_policy_available": self.native_token_policy_available,
            "alert_threshold_step": self.alert_step,
            "threshold_reached": blocked_rec is not None,
            "blocked_at_step": self.blocked_step,
            "tokens_at_block": blocked_rec.cumulative_tokens if blocked_rec else None,
            "enforced_by": blocked_rec.enforced_by if blocked_rec else None,
        }
