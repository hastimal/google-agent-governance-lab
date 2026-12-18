"""LLM transport interface: one call -> one normalized ``LLMCall`` record."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from shared.schemas import TokenUsage

OK = "ok"
BLOCKED = "blocked"   # rejected by token budget enforcement (gateway 429 or simulator)
ERROR = "error"       # any other failure after transport retries


@dataclass
class LLMCall:
    status: str
    text: str = ""
    usage: TokenUsage = field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    http_status: int | None = None
    retries: int = 0
    error: str | None = None
    enforced_by: str | None = None  # "agent_gateway" | "simulator" when blocked


class Transport(ABC):
    """Sends one prompt to a model. Implementations must never raise."""

    name: str = "transport"
    governed: bool = False

    @abstractmethod
    def generate(self, system: str, prompt: str) -> LLMCall: ...
