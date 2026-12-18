"""Scenario model + loader. A scenario scripts what the tools return at each step."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .tools import ToolResult, payload


class Phase(BaseModel):
    tool: str
    status: str = Field(pattern=r"^(ok|error|done)$")
    message: str
    repeat: int = Field(default=1, ge=1)


class Scenario(BaseModel):
    name: str
    description: str
    goal: str
    max_steps: int = Field(default=25, ge=1)
    payload_lines: int = Field(default=8, ge=0)
    script: list[Phase] = Field(default_factory=list)
    # Returned for every step after the script ends (runaway: never "done").
    after_script: Phase | None = None
    expected_status: str = "completed"

    def expanded(self) -> list[Phase]:
        return [p for p in self.script for _ in range(p.repeat)]

    def tool_result(self, step: int) -> ToolResult:
        phases = self.expanded()
        phase = phases[step - 1] if step <= len(phases) else self.after_script
        if phase is None:
            phase = Phase(tool="noop", status="done", message="nothing left to do")
        return ToolResult(phase.tool, phase.status, phase.message,
                          payload(step, self.payload_lines, phase.tool))

    def expected_requests(self) -> int | None:
        """Model calls needed to complete (script steps + final answer), if it completes."""
        phases = self.expanded()
        if phases and phases[-1].status == "done":
            return len(phases) + 1
        return None


def load_scenarios(path: str | Path) -> dict[str, Scenario]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    out: dict[str, Scenario] = {}
    for raw in data.get("scenarios", []):
        s = Scenario(**raw)
        if s.name in out:
            raise ValueError(f"duplicate scenario {s.name!r}")
        if s.expected_requests() is None and s.after_script is None:
            raise ValueError(f"scenario {s.name!r} neither finishes nor defines after_script")
        out[s.name] = s
    return out
