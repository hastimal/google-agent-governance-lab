"""Router B — Google ADK ``LlmAgent`` coordinator using Gemini.

Represents how routing typically looks inside a real agent framework: an
agent with instructions + output schema, executed by an ADK ``Runner`` with a
session. A fresh session is used per query so no history leaks between cases.
"""

from __future__ import annotations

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

    def _route(self, query: str) -> RoutingDecision:
        from google.genai import types

        session_id = uuid.uuid4().hex
        self.runner.session_service.create_session_sync(
            app_name=APP_NAME, user_id=USER_ID, session_id=session_id
        )
        message = types.Content(role="user", parts=[types.Part(text=query)])

        usage = TokenUsage()
        final_text: str | None = None
        for event in self.runner.run(user_id=USER_ID, session_id=session_id, new_message=message):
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
