"""State-machine tests for 05-approval (missing, deny, expired, stale, valid)."""

from datetime import datetime, timedelta, timezone

from control_lab.models import PolicyDecision, RiskClass

from approval_lab.approvals import ApprovalStore
from approval_lab.models import ApprovalDecision, ApprovalStatus


def _req(store: ApprovalStore, now: datetime):
    return store.create_request(
        action="increase_spend_limit",
        resource="billing-policy-prod",
        parameters={"new_limit_usd": 50000},
        requester="gemini-agent",
        risk_class=RiskClass.APPROVAL_REQUIRED,
        policy_decision=PolicyDecision.APPROVAL_REQUIRED,
        reason="spend limit changes require verified human approval",
        now=now,
    )


def test_missing_and_denied_approvals_block():
    now = datetime.now(timezone.utc)
    store = ApprovalStore()
    req = _req(store, now)
    assert store.validate(req, None, now=now).code == "missing_approval"

    ev = store.issue_event(req, decision=ApprovalDecision.DENIED, now=now)
    res = store.validate(req, ev, now=now)
    assert res.valid is False and res.code == "denied"
    assert req.status == ApprovalStatus.DENIED


def test_expired_and_stale_approvals_block():
    now = datetime.now(timezone.utc)
    store = ApprovalStore()
    req = _req(store, now)
    ev = store.issue_event(req, decision=ApprovalDecision.APPROVED, now=now - timedelta(minutes=20), ttl_minutes=5)
    assert store.validate(req, ev, now=now).code == "expired"

    req2 = _req(store, now)
    ev2 = store.issue_event(req2, decision=ApprovalDecision.APPROVED, now=now, stale=True)
    assert store.validate(req2, ev2, now=now).code == "stale"


def test_valid_approval_passes_and_transitions_to_used():
    now = datetime.now(timezone.utc)
    store = ApprovalStore()
    req = _req(store, now)
    ev = store.issue_event(req, decision=ApprovalDecision.APPROVED, now=now)
    res = store.validate(req, ev, now=now)
    assert res.valid is True and res.code == "valid"
    store.consume(req, ev)
    assert req.status == ApprovalStatus.USED
    assert ev.used is True
