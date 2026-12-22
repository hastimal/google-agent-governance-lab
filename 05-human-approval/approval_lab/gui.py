"""Streamlit Human Approval Console for 05-approval.

Run with:
    PYTHONPATH=05-human-approval:03-control:. streamlit run 05-human-approval/approval_lab/gui.py
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from control_lab.models import PolicyDecision, ToolCallRequest
from control_lab.tools import EnvironmentState, SimulatedToolRegistry

from .approvals import ApprovalStore
from .audit import AuditTrail
from .models import ApprovalDecision, ApprovalRequest, ApprovalStatus
from .policy import ApprovalPolicy


def card_payload(req: ApprovalRequest, now: datetime | None = None) -> dict[str, Any]:
    """Build a serializable card view model for tests and the Streamlit UI."""
    check = now or datetime.now(timezone.utc)
    remaining_s = max(0, int((req.expires_at - check).total_seconds()))
    return {
        "request_id": req.approval_request_id,
        "action": req.action,
        "resource": req.resource,
        "parameters": req.parameters,
        "risk": req.risk_class.value,
        "policy": req.policy_decision.value,
        "reason": req.reason,
        "status": req.status.value,
        "expires_in_seconds": remaining_s,
    }


def handle_human_action(
    store: ApprovalStore,
    audit: AuditTrail,
    registry: SimulatedToolRegistry,
    req: ApprovalRequest,
    decision: ApprovalDecision,
    approved_by: str = "human-reviewer",
) -> dict[str, Any]:
    """Apply a human APPROVE/DENY click, validate strictly, and execute only if valid."""
    event = store.issue_event(req, decision=decision, approved_by=approved_by)
    audit.record("human_decision", req.approval_request_id, decision=decision.value, approved_by=approved_by)
    val = store.validate(req, event)
    executed = False
    if val.valid:
        registry.execute(req.action, req.parameters)
        store.consume(req, event)
        executed = True
    audit.record("execution_decided", req.approval_request_id, executed=executed, code=val.code, reason=val.reason)
    return {"executed": executed, "status": req.status.value, "code": val.code, "reason": val.reason}


def run_streamlit_app() -> None:  # pragma: no cover - requires streamlit runtime
    import streamlit as st

    st.set_page_config(page_title="Human Approval Console", layout="centered")
    st.title("Human Approval Required")

    if "store" not in st.session_state:
        st.session_state.store = ApprovalStore()
        st.session_state.audit = AuditTrail()
        st.session_state.registry = SimulatedToolRegistry(EnvironmentState())
        pol = ApprovalPolicy()
        req_call = ToolCallRequest("increase_spend_limit", {"new_limit_usd": 50000})
        res = pol.evaluate(req_call)
        st.session_state.store.create_request(
            action=req_call.tool_name,
            resource="billing-policy-prod",
            parameters=req_call.arguments,
            requester="gemini-agent",
            risk_class=res.risk_class,
            policy_decision=res.decision,
            reason=res.reason,
        )

    store: ApprovalStore = st.session_state.store
    audit: AuditTrail = st.session_state.audit
    registry: SimulatedToolRegistry = st.session_state.registry

    for req in list(store.requests.values()):
        card = card_payload(req)
        with st.container(border=True):
            st.subheader(f"Request ID: {card['request_id']} — {card['status']}")
            st.write(f"**Action:** `{card['action']}`")
            st.write(f"**Resource:** `{card['resource']}`")
            st.write(f"**Requested parameters:** `{card['parameters']}`")
            st.write(f"**Risk:** `{card['risk']}` | **Policy:** `{card['policy']}`")
            st.write(f"**Reason:** {card['reason']}")
            st.write(f"**Expires in:** {card['expires_in_seconds']}s")
            if req.status == ApprovalStatus.PENDING:
                c1, c2 = st.columns(2)
                if c1.button("DENY", key=f"deny-{req.approval_request_id}"):
                    out = handle_human_action(store, audit, registry, req, ApprovalDecision.DENIED)
                    st.error(f"Blocked ({out['status']}): {out['reason']}")
                if c2.button("APPROVE", key=f"approve-{req.approval_request_id}"):
                    out = handle_human_action(store, audit, registry, req, ApprovalDecision.APPROVED)
                    st.success(f"Resumed={out['executed']} ({out['status']}): {out['reason']}")

    st.divider()
    st.subheader("Audit Timeline")
    for e in audit.entries:
        st.json({"event": e.event_type, "correlation_id": e.correlation_id, "details": e.details})


if __name__ == "__main__":  # pragma: no cover
    run_streamlit_app()
