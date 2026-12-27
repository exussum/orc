import pytest

from tests.harness import SCENARIOS
from tests.harness.scenario import scenario_simulation


@pytest.fixture
def house():
    with scenario_simulation(SCENARIOS) as house:
        yield house
