"""Offline tests for simulated tools and in-memory state mutations."""

from control_lab.tools import EnvironmentState, SimulatedToolRegistry


def test_read_tools_do_not_mutate_state():
    state = EnvironmentState()
    reg = SimulatedToolRegistry(state)
    info = reg.execute("get_project_info", {})
    assert info["resource_count"] == 4
    listed = reg.execute("list_resources", {"environment": "test"})
    assert listed["count"] == 2
    assert state.mutation_log == []


def test_write_and_destructive_tools_mutate_only_in_memory():
    state = EnvironmentState()
    reg = SimulatedToolRegistry(state)
    reg.execute("create_test_label", {"resource_id": "test-db-01", "key": "owner", "value": "qa"})
    assert state.resources["test-db-01"]["labels"]["owner"] == "qa"
    reg.execute("delete_resource", {"resource_id": "test-db-01"})
    assert "test-db-01" not in state.resources
    reg.execute("rotate_credential", {"credential_id": "prod-api-key"})
    assert state.credential_version == 2
    reg.execute("increase_spend_limit", {"new_limit_usd": 2000})
    assert state.spend_limit_usd == 2000.0
    assert len(state.mutation_log) == 4
