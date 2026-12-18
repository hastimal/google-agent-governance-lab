"""Router B — Google ADK ``LlmAgent`` coordinator using Gemini.

Represents how routing typically looks inside a real agent framework: an
agent with instructions + output schema, executed by an ADK ``Runner`` with a
session. A fresh session is used per query so no history leaks between cases.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import Any

from shared.schemas import Route, RoutingDecision, TokenUsage

from ..prompts import generative_system_prompt
from .base import Router, parse_route_json
from .generative import thinking_config

APP_NAME = "decision_lab_adk_router"
USER_ID = "benchmark"


class AdkRouter(Router):
    name = "adk"

    def __init__(self, routes: list[Route], model: str, runner: Any | None = None,
                 thinking_level: str | None = None):
        super().__init__(routes)
        self.model = model
        self.thinking_level = thinking_level or None
        self._thinking = thinking_config(thinking_level)
        self.runner = runner or self._build_runner()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_lock = threading.Lock()

    def _build_runner(self) -> Any:
        from google.adk.agents import LlmAgent
        from google.adk.runners import InMemoryRunner
        from google.genai import types
        from pydantic import BaseModel, Field

        class RouteChoice(BaseModel):
            route: str = Field(description="One destination id: " + ", ".join(self.route_ids))
            confidence: float = Field(ge=0.0, le=1.0)

        agent = LlmAgent(
            name="router_agent",
            model=self.model,
            description="Routes customer messages to one specialist agent or tool.",
            instruction=generative_system_prompt(self.routes),
            output_schema=RouteChoice,
            generate_content_config=types.GenerateContentConfig(
                temperature=0.0, thinking_config=self._thinking
            ),
            disallow_transfer_to_parent=True,
            disallow_transfer_to_peers=True,
        )
        return InMemoryRunner(agent=agent, app_name=APP_NAME)

    # --- async bridge -------------------------------------------------------
    # ADK's session + runner APIs are async. Router.route() is synchronous, so
    # each AdkRouter owns ONE long-lived event loop on a daemon thread and
    # submits every request to it. Reusing a single loop keeps async clients
    # (httpx / genai) bound to a live loop across requests and is safe with the
    # runner's thread-pool concurrency (run_coroutine_threadsafe is thread-safe).
    def _loop_(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(
                    target=self._loop.run_forever, name="adk-router-loop", daemon=True
                ).start()
            return self._loop

    def close(self) -> None:
        """Stop the background event loop (optional; it is a daemon thread)."""
        with self._loop_lock:
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._loop = None

    def _route(self, query: str) -> RoutingDecision:
        future = asyncio.run_coroutine_threadsafe(self._route_async(query), self._loop_())
        return future.result()

    async def _route_async(self, query: str) -> RoutingDecision:
        from google.genai import types

        # Fresh session per request: no conversation history leaks across cases.
        session = await self.runner.session_service.create_session(
            app_name=APP_NAME, user_id=USER_ID, session_id=uuid.uuid4().hex
        )
        message = types.Content(role="user", parts=[types.Part(text=query)])

        usage = TokenUsage()
        final_text: str | None = None
        async for event in self.runner.run_async(
            user_id=USER_ID, session_id=session.id, new_message=message
        ):
            um = getattr(event, "usage_metadata", None)
            if um is not None:
                usage = usage + TokenUsage(
                    input_tokens=um.prompt_token_count or 0,
                    output_tokens=um.candidates_token_count or 0,
                    thinking_tokens=getattr(um, "thoughts_token_count", None) or 0,
                )
            if event.is_final_response() and event.content and event.content.parts:
                final_text = "".join(p.text or "" for p in event.content.parts)

        route, conf, valid = parse_route_json(final_text, self.route_ids)
        return RoutingDecision(route=route, confidence=conf, valid=valid, usage=usage)
