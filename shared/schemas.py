"""Typed data models shared across lab modules."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, field_validator


class Route(BaseModel):
    """A destination an agent router can choose: a sub-agent or a tool."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    kind: str = Field(default="agent", pattern=r"^(agent|tool|fallback)$")
    description: str

    @field_validator("description")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("description must not be empty")
        return v.strip()


class EvalCase(BaseModel):
    """One labeled example in an evaluation dataset."""

    id: str
    query: str
    expected_route: str
    category: str = "clear"
    notes: str = ""


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens + self.thinking_tokens

    def __add__(self, other: "TokenUsage") -> "TokenUsage":
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            thinking_tokens=self.thinking_tokens + other.thinking_tokens,
        )


class RoutingDecision(BaseModel):
    """Normalized output of any router implementation."""

    route: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    probabilities: dict[str, float] = Field(default_factory=dict)
    usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: float = 0.0
    valid: bool = True
    error: str | None = None
    raw: Any = None


class CaseResult(BaseModel):
    """A router's decision for a single eval case (one repeat)."""

    router: str
    case_id: str
    repeat: int
    category: str
    query: str
    expected_route: str
    predicted_route: str | None
    correct: bool
    confidence: float | None
    latency_ms: float
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    valid: bool
    error: str | None = None
    probabilities: dict[str, float] = Field(default_factory=dict)
