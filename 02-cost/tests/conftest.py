import pytest

from cost_lab import DEFAULT_SCENARIOS
from cost_lab.config import CostSettings
from cost_lab.scenarios import load_scenarios


@pytest.fixture(scope="session")
def scenarios():
    return load_scenarios(DEFAULT_SCENARIOS)


@pytest.fixture
def cfg():
    return CostSettings(budget_override=None, max_steps=25, max_tokens_safety=60000,
                        gateway_mode="regional_endpoint", gateway_region="",
                        gateway_url="", gateway_headers={},
                        token_group_header="x-cost-lab-token-group")
