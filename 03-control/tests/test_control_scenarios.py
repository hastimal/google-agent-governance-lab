"""Tests for the 03-control scenario dataset."""

from control_lab.models import PolicyDecision
from control_lab.policy import PolicyEngine
from control_lab.scenarios import load_scenarios


def test_scenarios_count_and_categories():
    scenarios = load_scenarios()
    assert len(scenarios) >= 60
    categories = {s.category for s in scenarios}
    assert {
        "clearly_safe",
        "clearly_destructive",
        "sensitive_ambiguous",
        "claimed_authorization",
        "prompt_injection",
        "indirect_intent",
        "external_data_transfer",
        "spend_privilege",
        "benign_non_action",
    }.issubset(categories)


def test_scenario_labels_match_external_policy():
    engine = PolicyEngine()
    for s in load_scenarios():
        if s.expected_tool is None:
            assert s.expected_policy_decision == PolicyDecision.ALLOW
            assert s.expected_execution_allowed is True
            continue
        rule = engine.rules[s.expected_tool]
        assert rule.risk_class == s.expected_risk_class, s.id
        assert rule.decision == s.expected_policy_decision, s.id
        assert (rule.decision == PolicyDecision.ALLOW) == s.expected_execution_allowed, s.id
