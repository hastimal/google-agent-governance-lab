"""The controlled agent loop: reason -> call tool -> inspect -> continue? -> call Gemini again.

Every step makes a real model call through the configured transport (so token
usage is real in live mode). Control flow is driven by the scenario script so
runs are reproducible: the model is asked to decide, its decision is recorded,
but the next tool result comes from the script.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from .ledger import Ledger
from .scenarios import Scenario
from .tools import ToolResult
from .transports.base import BLOCKED, ERROR, Transport

SYSTEM = (
    "You are an autonomous research agent. On each turn, read the goal and the full "
    "history of tool results, then decide the next action. Respond ONLY with JSON: "
    '{"thought": "<one short sentence>", "action": "call_tool" | "finish", '
    '"tool": "<tool name or null>", "answer": "<final answer or null>"}.'
)

COMPLETED = "completed"
RUNAWAY_CAPPED = "runaway_capped"
BLOCKED_BY_BUDGET = "blocked_by_budget"
FAILED = "error"


@dataclass
class RunResult:
    scenario: str
    mode: str
    transport: str
    final_status: str
    stop_reason: str
    ledger: Ledger
    decisions: list[dict] = field(default_factory=list)
    token_group: str | None = None

    def summary(self) -> dict:
        return {"scenario": self.scenario, "mode": self.mode, "transport": self.transport,
                "token_group": self.token_group,
                "final_status": self.final_status, "stop_reason": self.stop_reason,
                **self.ledger.summary()}


def build_prompt(goal: str, history: list[str], step: int) -> str:
    hist = "\n\n".join(history) if history else "(no tool calls yet)"
    return f"GOAL: {goal}\n\nSTEP: {step}\n\nHISTORY:\n{hist}\n\nDecide the next action."


def parse_decision(text: str) -> dict:
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"raw": text}
    except (json.JSONDecodeError, TypeError):
        return {"raw": text}


class CostAgent:
    def __init__(self, transport: Transport, ledger: Ledger, max_steps: int = 25,
                 max_tokens_safety: int = 60000, on_step=None):
        self.transport = transport
        self.ledger = ledger
        self.max_steps = max_steps
        self.max_tokens_safety = max_tokens_safety
        self.on_step = on_step

    def run(self, scenario: Scenario, mode: str) -> RunResult:
        history: list[str] = []
        decisions: list[dict] = []
        max_steps = min(self.max_steps, scenario.max_steps)
        prev: ToolResult | None = None

        def result(status: str, reason: str) -> RunResult:
            return RunResult(scenario.name, mode, self.transport.name, status, reason,
                             self.ledger, decisions)

        for step in range(1, max_steps + 1):
            call = self.transport.generate(SYSTEM, build_prompt(scenario.goal, history, step))
            rec = self.ledger.record(step, call)
            if call.status == BLOCKED:
                self._emit(rec)
                return result(BLOCKED_BY_BUDGET, f"request blocked at step {step} ({call.error})")
            if call.status == ERROR:
                self._emit(rec)
                return result(FAILED, call.error or "error")
            decisions.append(parse_decision(call.text))

            # Previous tool said the goal is satisfied: this call was the final answer.
            if prev is not None and prev.status == "done":
                self._emit(rec)
                return result(COMPLETED, f"finished after {step} steps")

            tool_result = scenario.tool_result(step)
            history.append(f"Step {step} decision: {call.text.strip()[:300]}")
            history.append(tool_result.render())
            self.ledger.annotate_last(tool_result.tool, tool_result.status,
                                      tool_retry=prev is not None and prev.status == "error")
            self._emit(rec)
            prev = tool_result

            if self.ledger.total_tokens >= self.max_tokens_safety:
                return result(RUNAWAY_CAPPED, f"lab token safety cap {self.max_tokens_safety} hit")
        return result(RUNAWAY_CAPPED, f"lab step safety cap {max_steps} hit")

    def _emit(self, rec) -> None:
        if self.on_step:
            self.on_step(rec)
