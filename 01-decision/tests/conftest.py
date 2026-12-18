import pytest

from decision_lab import DEFAULT_DATASET, DEFAULT_ROUTES
from shared.dataset import load_cases, load_routes


@pytest.fixture(scope="session")
def routes():
    return load_routes(DEFAULT_ROUTES)


@pytest.fixture(scope="session")
def cases():
    return load_cases(DEFAULT_DATASET)
