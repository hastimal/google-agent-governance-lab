"""Structured audit trail recording every approval and execution step."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class AuditEntry:
    event_type: str
    correlation_id: str
    timestamp_utc: str
    details: dict[str, Any] = field(default_factory=dict)


class AuditTrail:
    """Append-only in-memory audit timeline for reconstructing approval decisions."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    def record(self, event_type: str, correlation_id: str, **details: Any) -> None:
        self.entries.append(
            AuditEntry(
                event_type=event_type,
                correlation_id=correlation_id,
                timestamp_utc=datetime.now(timezone.utc).isoformat(),
                details=details,
            )
        )

    def for_correlation(self, correlation_id: str) -> list[AuditEntry]:
        return [e for e in self.entries if e.correlation_id == correlation_id]

    def is_reconstructable(self, correlation_id: str) -> bool:
        types = {e.event_type for e in self.for_correlation(correlation_id)}
        return {"request_received", "policy_evaluated", "execution_decided"}.issubset(types)
