"""Deterministic mock tools whose outputs are scripted by the scenario.

Tool results deliberately carry a payload (``payload_lines``) so the agent's
context — and therefore input tokens per call — grows every step, the way
real search/fetch tools inflate an agent's context.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolResult:
    tool: str
    status: str      # "ok" (keep going) | "error" (retry) | "done" (goal satisfied)
    message: str
    payload: str = ""

    def render(self) -> str:
        body = f"[{self.tool}] status={self.status}: {self.message}"
        return f"{body}\n{self.payload}" if self.payload else body


def payload(step: int, lines: int, topic: str) -> str:
    """Deterministic filler text (~12 tokens per line)."""
    return "\n".join(
        f"  record {step}.{i}: {topic} reference entry #{step * 100 + i}, unchanged since last check"
        for i in range(1, lines + 1)
    )
