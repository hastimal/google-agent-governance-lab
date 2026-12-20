"""Environment-driven configuration shared by every lab module.

Values are read lazily via :func:`get_settings` so tests can override the
environment, while ``settings`` remains available for backwards compatibility.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache

try:  # python-dotenv is optional at runtime
    from dotenv import load_dotenv

    load_dotenv(override=False)
except ImportError:  # pragma: no cover
    pass


def _env_bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _resolve_enterprise(default: bool = True) -> bool:
    """Decide whether to use the enterprise (Vertex AI / Agent Platform) endpoint.

    Precedence mirrors the google-genai SDK:
      1. ``GOOGLE_GENAI_USE_ENTERPRISE`` (current variable) when set;
      2. ``GOOGLE_GENAI_USE_VERTEXAI`` (deprecated, backward compatibility only);
      3. ``default`` (enterprise).
    """
    for name in ("GOOGLE_GENAI_USE_ENTERPRISE", "GOOGLE_GENAI_USE_VERTEXAI"):
        raw = os.getenv(name)
        if raw is not None and raw.strip():
            return raw.strip().lower() in {"1", "true", "yes", "on"}
    return default


@dataclass(frozen=True)
class Settings:
    project_id: str = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_PROJECT", ""))
    location: str = field(default_factory=lambda: os.getenv("GOOGLE_CLOUD_LOCATION", "global"))
    use_enterprise: bool = field(default_factory=_resolve_enterprise)
    api_key: str = field(default_factory=lambda: os.getenv("GOOGLE_API_KEY", ""), repr=False)

    # Models
    generative_model: str = field(
        default_factory=lambda: os.getenv("DECISION_LAB_GENERATIVE_MODEL", "gemini-3.8-flash")
    )
    adk_model: str = field(
        default_factory=lambda: os.getenv(
            "DECISION_LAB_ADK_MODEL",
            os.getenv("DECISION_LAB_GENERATIVE_MODEL", "gemini-3.8-flash"),
        )
    )
    decision_model: str = field(
        default_factory=lambda: os.getenv("DECISION_LAB_DECISION_MODEL", "gemini-decision-2")
    )

    # Thinking level for generative routers (A and B). MINIMAL|LOW|MEDIUM|HIGH;
    # empty string = model default. Applied identically to both for a fair comparison.
    thinking_level: str = field(
        default_factory=lambda: os.getenv("DECISION_LAB_THINKING_LEVEL", "LOW").strip().upper()
    )

    # Runtime
    request_timeout_s: float = field(default_factory=lambda: _env_float("DECISION_LAB_TIMEOUT_S", 60.0))

    # Pricing (USD per 1M tokens) — override to match your contract / current list price.
    price_generative_input: float = field(
        default_factory=lambda: _env_float("PRICE_GENERATIVE_INPUT_PER_M", 0.30)
    )
    price_generative_output: float = field(
        default_factory=lambda: _env_float("PRICE_GENERATIVE_OUTPUT_PER_M", 2.50)
    )
    price_decision_input: float = field(
        default_factory=lambda: _env_float("PRICE_DECISION_INPUT_PER_M", 0.10)
    )

    @property
    def use_vertex_ai(self) -> bool:
        """Deprecated alias for :attr:`use_enterprise`."""
        return self.use_enterprise


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
