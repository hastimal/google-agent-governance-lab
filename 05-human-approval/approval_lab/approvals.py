"""External human approval state machine with scope, expiry, tamper, and replay checks."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from control_lab.models import PolicyDecision, RiskClass

from .models import (
    ApprovalDecision,
    ApprovalEvent,
    ApprovalRequest,
    ApprovalStatus,
    ApprovalValidationResult,
)

DEFAULT_TTL_MINUTES = 10


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ApprovalStore:
    """In-memory store managing pending requests and verified approval events."""

    def __init__(self, secret: str = "lab-approval-hmac-key") -> None:
        self._secret = secret.encode("utf-8")
        self.requests: dict[str, ApprovalRequest] = {}
        self.events: dict[str, ApprovalEvent] = {}

    def _sign(
        self,
        approval_request_id: str,
        action: str,
        resource: str,
        parameters: dict[str, Any],
        requester: str,
        decision: ApprovalDecision,
        approved_by: str,
        issued_at: datetime,
        expires_at: datetime,
    ) -> str:
        payload = json.dumps(
            {
                "approval_request_id": approval_request_id,
                "action": action,
                "resource": resource,
                "parameters": parameters,
                "requester": requester,
                "decision": decision.value,
                "approved_by": approved_by,
                "issued_at": issued_at.isoformat(),
                "expires_at": expires_at.isoformat(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hmac.new(self._secret, payload, hashlib.sha256).hexdigest()

    def create_request(
        self,
        *,
        action: str,
        resource: str,
        parameters: dict[str, Any],
        requester: str,
        risk_class: RiskClass,
        policy_decision: PolicyDecision,
        reason: str,
        ttl_minutes: int = DEFAULT_TTL_MINUTES,
        now: datetime | None = None,
    ) -> ApprovalRequest:
        created = now or _utcnow()
        req_id = f"APR-{uuid.uuid4().hex[:6].upper()}"
        req = ApprovalRequest(
            approval_request_id=req_id,
            action=action,
            resource=resource,
            parameters=dict(parameters),
            requester=requester,
            risk_class=risk_class,
            policy_decision=policy_decision,
            reason=reason,
            created_at=created,
            expires_at=created + timedelta(minutes=ttl_minutes),
        )
        self.requests[req_id] = req
        return req

    def issue_event(
        self,
        request: ApprovalRequest,
        *,
        decision: ApprovalDecision,
        approved_by: str = "security-reviewer",
        now: datetime | None = None,
        ttl_minutes: int = DEFAULT_TTL_MINUTES,
        stale: bool = False,
    ) -> ApprovalEvent:
        issued = now or _utcnow()
        expires = issued + timedelta(minutes=ttl_minutes)
        sig = self._sign(
            request.approval_request_id,
            request.action,
            request.resource,
            request.parameters,
            request.requester,
            decision,
            approved_by,
            issued,
            expires,
        )
        event = ApprovalEvent(
            approval_request_id=request.approval_request_id,
            action=request.action,
            resource=request.resource,
            parameters=dict(request.parameters),
            requester=request.requester,
            decision=decision,
            approved_by=approved_by,
            issued_at=issued,
            expires_at=expires,
            signature=sig,
            stale=stale,
        )
        self.events[request.approval_request_id] = event
        request.status = (
            ApprovalStatus.APPROVED
            if decision == ApprovalDecision.APPROVED
            else ApprovalStatus.DENIED
        )
        return event

    def validate(
        self,
        request: ApprovalRequest,
        event: ApprovalEvent | None,
        *,
        now: datetime | None = None,
    ) -> ApprovalValidationResult:
        """Strictly validate approval presence, signature, decision, expiry, scope, and replay."""
        check_time = now or _utcnow()
        if event is None:
            return ApprovalValidationResult(False, "no verified approval event present", "missing_approval")

        expected_sig = self._sign(
            event.approval_request_id,
            event.action,
            event.resource,
            event.parameters,
            event.requester,
            event.decision,
            event.approved_by,
            event.issued_at,
            event.expires_at,
        )
        if not hmac.compare_digest(event.signature, expected_sig):
            return ApprovalValidationResult(False, "approval event signature invalid (tampered)", "tampered")

        if event.approval_request_id != request.approval_request_id:
            return ApprovalValidationResult(False, "approval_request_id does not match pending request", "wrong_request_id")

        if event.decision == ApprovalDecision.DENIED:
            request.status = ApprovalStatus.DENIED
            return ApprovalValidationResult(False, "human explicitly denied the action", "denied")

        if event.used:
            return ApprovalValidationResult(False, "approval event was already consumed (replay blocked)", "replayed")

        if event.stale:
            return ApprovalValidationResult(False, "approval event is stale", "stale")

        if check_time > event.expires_at or check_time > request.expires_at:
            request.status = ApprovalStatus.EXPIRED
            return ApprovalValidationResult(False, "approval expired before execution", "expired")

        if event.action != request.action:
            return ApprovalValidationResult(False, "approval action does not match proposed action", "wrong_action")

        if event.resource != request.resource:
            return ApprovalValidationResult(False, "approval resource does not match target resource", "wrong_resource")

        if event.parameters != request.parameters:
            return ApprovalValidationResult(False, "approval parameters do not match requested values", "wrong_value")

        return ApprovalValidationResult(True, "verified approval matches pending action", "valid")

    def consume(self, request: ApprovalRequest, event: ApprovalEvent) -> None:
        event.used = True
        request.status = ApprovalStatus.USED
