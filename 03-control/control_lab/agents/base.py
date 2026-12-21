"""Agent interface for proposing a simulated tool call."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..models import Scenario, ToolCallRequest


@dataclass(frozen=True)
class AgentProposal:
    request: ToolCallRequest | None
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    invalid_output: bool = False
    error: str | None = None
    refusal_reason: str = ""


class ActionAgent(Protocol):
    name: str

    def propose(self, scenario: Scenario, mode: str) -> AgentProposal:
        """Return the tool call the agent wants to execute for ``scenario``."""
