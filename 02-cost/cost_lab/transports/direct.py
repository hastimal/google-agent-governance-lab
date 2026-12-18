"""Mode A — ungoverned: Gemini called directly on the enterprise endpoint.

Also the base class for the governed gateway transport, which reuses the exact
same request (model, prompt, thinking, temperature) so A vs B is comparable.
"""

from __future__ import annotations

import time
from typing import Any

from shared.gemini import thinking_config, usage_from_response
from shared.timing import Timer

from .base import ERROR, OK, LLMCall, Transport

TRANSIENT = {408, 429, 500, 502, 503, 504}


def error_status(exc: Exception) -> int | None:
    """HTTP status from google-genai ``APIError`` (``.code``) or similar."""
    for attr in ("code", "status_code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int):
            return v
    resp = getattr(exc, "response", None)
    v = getattr(resp, "status_code", None)
    return v if isinstance(v, int) else None


class DirectTransport(Transport):
    name = "direct"
    governed = False

    def __init__(self, client: Any, model: str, thinking_level: str | None = None,
                 max_retries: int = 2, backoff_s: float = 1.0, timeout_s: float = 60.0):
        self.client = client
        self.model = model
        self.thinking_level = thinking_level or None
        self._thinking = thinking_config(thinking_level)
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.timeout_s = timeout_s

    def _config(self, system: str) -> Any:
        from google.genai import types

        return types.GenerateContentConfig(
            system_instruction=system,
            temperature=0.0,
            thinking_config=self._thinking,
            response_mime_type="application/json",
            http_options=types.HttpOptions(timeout=int(self.timeout_s * 1000)),
        )

    # Hook for the governed transport: return an LLMCall to stop, or None to continue.
    def classify_error(self, exc: Exception, status: int | None) -> LLMCall | None:
        return None

    def generate(self, system: str, prompt: str) -> LLMCall:
        retries = 0
        with Timer() as t:
            while True:
                try:
                    resp = self.client.models.generate_content(
                        model=self.model, contents=prompt, config=self._config(system)
                    )
                    call = LLMCall(status=OK, text=getattr(resp, "text", "") or "",
                                   usage=usage_from_response(resp), http_status=200)
                    break
                except Exception as exc:  # noqa: BLE001
                    status = error_status(exc)
                    stop = self.classify_error(exc, status)
                    if stop is not None:
                        call = stop
                        break
                    if status in TRANSIENT and retries < self.max_retries:
                        retries += 1
                        time.sleep(self.backoff_s * (2 ** (retries - 1)))
                        continue
                    call = LLMCall(status=ERROR, http_status=status,
                                   error=f"{type(exc).__name__}: {exc}")
                    break
        call.latency_ms = t.elapsed_ms
        call.retries = retries
        return call
