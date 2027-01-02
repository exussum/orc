from datetime import datetime

from orc_extras.sim.simulator import Log

from orc import api, config


def test_work_day_reset_runs_at_1am(house):
    house.at(datetime(2024, 1, 2, 0, 30, tzinfo=config.settings.tz))
    api.rebuild_iot_schedule()
    house.wait(minutes=40)

    assert house.rows(Log) == [[Log("01:00", "routine", "Running `Reset`")]]


def test_routine_needing_ann_skipped_if_absent(house):
    house.at(datetime(2024, 1, 2, 1, 30, tzinfo=config.settings.tz))
    api.rebuild_iot_schedule()
    house.wait(minutes=40)

    assert house.rows(Log) == [[Log("02:00", "routine", "Running `Night`"), Log("02:00", "routine", "skipped: Ann absent")]]
