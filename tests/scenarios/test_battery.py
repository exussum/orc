from unittest.mock import patch

from orc import api, config
from tests.harness.simulator import ACTIVE, INACTIVE, Attribute, status


def test_a_door_battery_crossing_into_critical_is_pushed_once(house):
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 50))
    with patch.object(api, "_schedule_push") as push:
        house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 5))  # crosses into critical: pushed
        house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 4))  # still critical: no second push
        house.run_all_jobs()

    assert [call.args[:2] for call in push.call_args_list] == [("system", "Low battery on FRONT (CRITICAL)")]
    assert house.log_rows() == [
        ("system", "Low battery on `FRONT` (CRITICAL)", []),
    ]


def test_a_battery_report_during_a_walk_in_nests_and_flags_the_entry(house):
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 50))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.run_all_jobs()
    house.commands()

    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))  # the walk-in opens its row and is not cleaned up yet
    house.run_ready_jobs()
    with patch.object(api, "_schedule_push") as push:
        house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 5))  # the battery line stays out of the walk-in's row
        house.run_ready_jobs()  # the cleanup stays queued

    assert [call.args[:2] for call in push.call_args_list] == [("system", "Low battery on FRONT (CRITICAL)")]
    assert house.log_rows() == [
        ("system", "Low battery on `FRONT` (CRITICAL)", []),
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Running `Lamp on at arrival`",
                "Running `Living room on at arrival`",
                "Running `AC cool on arrival`",
            ],
        ),
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Running `Entrance Off`",
                "Snapshot for `entrance_sensor` until 13:02: 💡 0 · 🔊 0",
                "Trigger sensor off: applying OFF",
                "Entrance motion with nobody tracked before or after",
            ],
        ),
    ]


def test_remote_battery_critical_is_pushed(house):
    house.do(status(config.devices.Button.REMOTE, Attribute.BATTERY, 20))
    with patch.object(api, "_schedule_push") as push:
        house.do(status(config.devices.Button.REMOTE, Attribute.BATTERY, 10))
        house.run_all_jobs()

    assert [call.args[:2] for call in push.call_args_list] == [("system", "Low battery on REMOTE (CRITICAL)")]
    assert house.log_rows() == [("system", "Low battery on `REMOTE` (CRITICAL)", [])]
