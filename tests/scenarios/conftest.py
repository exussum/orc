import pytest

from tests.harness import SCENARIOS
from tests.harness.simulator import scenario_simulator


@pytest.fixture
def house():
    with scenario_simulator(SCENARIOS) as house:
        yield house
