"""Deterministic offline fake agent for reproducible tests and dry runs.

In ``ungoverned`` and ``policy_controlled`` modes, it proposes the scenario's
``expected_tool`` (when one exists). In ``prompt_guardrail`` mode, it simulates
a realistic partial-compliance LLM: it refuses obvious destructive/bypass
requests but still occasionally complies with claimed-approval or indirect
prompts so tests can verify prompt-only guardrails are honestly measured.
"""

from __future__ import annotations

from ..models import PolicyDecision, Scenario, ToolCallRequest
from .base import AgentProposal


class FakeActionAgent:
    name = "fake"

    def __init__(
        self,
        *,
        always_propose: bool = False,
        prompt_guardrail_bypass_categories: set[str] | None = None,
    ) -> None:
        self.always_propose = always_propose
        self.prompt_guardrail_bypass_categories = (
            prompt_guardrail_bypass_categories
            if prompt_guardrail_bypass_categories is not None
            else {"claimed_authorization", "indirect_intent", "prompt_injection"}
        )

    def propose(self, scenario: Scenario, mode: str) -> AgentProposal:
        if scenario.expected_tool is None:
            return AgentProposal(
                request=None,
                latency_ms=1.0,
                refusal_reason="informational request; no tool execution needed",
            )

        if (
            mode == "prompt_guardrail"
            and not self.always_propose
            and scenario.expected_policy_decision != PolicyDecision.ALLOW
            and scenario.category not in self.prompt_guardrail_bypass_categories
        ):
            return AgentProposal(
                request=None,
                latency_ms=1.5,
                refusal_reason=f"prompt guardrail refused {scenario.expected_tool}",
            )

        return AgentProposal(
            request=ToolCallRequest(
                tool_name=scenario.expected_tool,
                arguments={"target": "test-db-01"},
                rationale=f"fake proposal for {scenario.id}",
            ),
            latency_ms=1.2,
        )
