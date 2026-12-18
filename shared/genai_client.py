"""Factory for ``google.genai.Client`` (Vertex AI or Gemini Developer API)."""

from __future__ import annotations

from typing import Any

from shared.config import Settings, get_settings


class ConfigurationError(RuntimeError):
    """Raised when credentials / project settings are missing."""


def build_client(settings: Settings | None = None) -> Any:
    """Return a configured ``genai.Client``.

    The enterprise endpoint (Vertex AI / Agent Platform) is used when
    ``GOOGLE_GENAI_USE_ENTERPRISE=true`` (default; the deprecated
    ``GOOGLE_GENAI_USE_VERTEXAI`` is honored only as a fallback), relying on
    Application Default Credentials. Otherwise ``GOOGLE_API_KEY`` is required.
    """
    s = settings or get_settings()
    from google import genai  # imported lazily so offline tests never need it

    if s.use_enterprise:
        if not s.project_id or s.project_id == "your-project-id":
            raise ConfigurationError(
                "GOOGLE_CLOUD_PROJECT must be set when GOOGLE_GENAI_USE_ENTERPRISE=true"
            )
        return genai.Client(enterprise=True, project=s.project_id, location=s.location)
    if not s.api_key:
        raise ConfigurationError(
            "GOOGLE_API_KEY must be set when GOOGLE_GENAI_USE_ENTERPRISE=false"
        )
    return genai.Client(enterprise=False, api_key=s.api_key)
