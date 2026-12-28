from orc import config
from orc import model as m
from tests.harness import NOON
from tests.harness.simulator import status


def test_button_press_runs_off_network_thread(house):
    house.at(NOON)
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, 1))
    assert house.commands() == []

    house.run_all_jobs()
    assert house.commands() == [("LAMP", "on"), ("DEN", "on")]
