from orc import config
from orc import model as m
from orc.simulation import status
from tests.harness import NOON


def test_button_press_runs_off_network_thread(house):
    house.at(NOON)
    house.do(status(config.devices.Button.REMOTE, m.ButtonEvent.PUSHED, 1))
    assert house.commands() == []

    house.run_all_jobs()
    assert house.commands() == [("LAMP", "on"), ("DEN", "on")]
