import pytest

from tests.harness import SCENARIOS, scenario_simulator


@pytest.fixture
def house():
    with scenario_simulator(SCENARIOS) as house:
        yield house
