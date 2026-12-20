"""Small Gemini helpers shared across modules (thinking config, usage extraction).

Added for Module 02; Module 01 keeps its own equivalent code unchanged.
"""

from __future__ import annotations

from typing import Any

from shared.schemas import TokenUsage

VALID_THINKING_LEVELS = ("MINIMAL", "LOW", "MEDIUM", "HIGH")


def thinking_config(level: str | None) -> Any:
    """``types.ThinkingConfig`` for ``level``; ``None`` means model default."""
    if not level:
        return None
    level = level.strip().upper()
    if level not in VALID_THINKING_LEVELS:
        raise ValueError(f"invalid thinking level {level!r}; use one of {VALID_THINKING_LEVELS}")
    from google.genai import types

    return types.ThinkingConfig(thinking_level=level)


def usage_from_response(resp: Any) -> TokenUsage:
    """Extract token usage from a ``generate_content`` response."""
    um = getattr(resp, "usage_metadata", None)
    if um is None:
        return TokenUsage()
    return TokenUsage(
        input_tokens=getattr(um, "prompt_token_count", None) or 0,
        output_tokens=getattr(um, "candidates_token_count", None) or 0,
        thinking_tokens=getattr(um, "thoughts_token_count", None) or 0,
    )


def cost_usd(usage: TokenUsage, price_in_per_m: float, price_out_per_m: float) -> float:
    """Estimated cost; thinking tokens are billed as output tokens."""
    return (
        usage.input_tokens / 1e6 * price_in_per_m
        + (usage.output_tokens + usage.thinking_tokens) / 1e6 * price_out_per_m
    )
