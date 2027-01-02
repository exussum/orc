from datetime import datetime

from orc_extras.sim.simulator import Log, Set

from orc import api, config


def test_day_off_moves_reset_from_1am_to_11pm(house):
    house.at(datetime(2024, 1, 2, 0, 30, tzinfo=config.settings.tz))
    api.rebuild_iot_schedule()
    house.press_theme("day off")
    house.wait(hours=23)

    assert house.events(Log) == [
        Log("00:30", "manual", "Theme override set: `day off` 2024-01-02..2024-01-02"),
        Log("23:00", "routine", "Running `Reset`"),
    ]


def test_theme_change_skips_passed_1am_reset(house):
    house.at(datetime(2024, 1, 2, 12, tzinfo=config.settings.tz))
    api.rebuild_iot_schedule()
    house.press_theme("day off")
    house.wait(minutes=1)
    house.press_theme("")  # back to the work day, whose 1:00 Reset has passed
    house.wait(minutes=1)

    assert house.events(Set) == []
