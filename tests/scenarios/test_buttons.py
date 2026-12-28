from orc import config
from orc import model as m
from tests.harness.simulator import Set, status


def test_press_runs_its_routine(house):
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, 1))
    house.run_ready_jobs()

    assert house.did(Set) == [Set("12:00", "LAMP", "on"), Set("12:00", "DEN", "on")]
