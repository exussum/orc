from datetime import UTC, datetime, timedelta

from orc import config
from orc.model import AcMode, AcState
from tests.harness import NOON
from tests.harness.simulator import ACTIVE, INACTIVE, OPEN, Attribute, status

LATE = datetime(2024, 1, 2, 4, tzinfo=UTC)  # 23:00 America/New_York


def test_arrival_in_daytime_runs_day_window(house):
    house.at(NOON)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_all_jobs()

    assert house.commands() == [
        ("LAMP", "on"),
        ("DEN", "on"),
        ("LAMP", "off"),  # the cleanup finds nobody home and applies the shutdown
        ("DEN", "off"),
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Snapshot for `entrance_sensor` until 13:02: 💡 0 · 🔊 0",
                "Trigger sensor off: applying OFF",
                "Entrance motion with nobody tracked before or after",
            ],
        ),
    ]


def test_arrival_at_night_runs_night_window(house):
    house.at(LATE)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_all_jobs()

    assert house.commands() == [
        ("LAMP", "off"),  # the night window only silences the Chromecast; the cleanup's shutdown turns the lights off
        ("DEN", "off"),
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Night` rules",
                "Snapshot for `entrance_sensor` until 00:02: 💡 0 · 🔊 0",
                "Trigger sensor off: applying OFF",
                "Entrance motion with nobody tracked before or after",
            ],
        ),
    ]


def test_motion_clear_runs_inside_routine(house):
    house.at(NOON)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.run_all_jobs()

    assert house.commands() == [
        ("LAMP", "off"),  # the inside routine
        ("DEN", "off"),
        ("LAMP", "off"),  # then the cleanup's shutdown
        ("DEN", "off"),
    ]
    assert house.log_rows() == [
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


def test_visit_with_someone_inside_skips_shutdown(house):
    house.on_network("Cy")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_all_jobs()

    assert house.present() == {"Cy"}
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `Cy`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_two_sensor_triggers_make_two_log_rows(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_all_jobs()
    house.advance(timedelta(minutes=1))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.run_all_jobs()

    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Running `Entrance Off`",
                "Running `AC off on clear`",
                "Trigger sensor off: applying OFF",
                "Entrance motion with nobody tracked before or after",
            ],
        ),
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Snapshot for `entrance_sensor` until 13:02: 💡 0 · 🔊 0",
                "Trigger sensor off: applying OFF",
                "Entrance motion with nobody tracked before or after",
            ],
        ),
    ]


def test_clear_during_visit_nests_under_same_row(house):
    house.on_network("Cy")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()  # the arrival runs and queues the cleanup
    house.advance(timedelta(seconds=60))  # the sensor clears a minute later, before the cleanup runs
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.run_all_jobs()

    assert house.commands() == [
        ("LAMP", "on"),  # the Day window
        ("DEN", "on"),
        ("LAMP", "off"),  # the inside routine
        ("DEN", "off"),
        ("BEDROOM", AcState(power="off")),  # the sensor's clear react
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Running `Entrance Off`",
                "Running `AC off on clear`",
                "Presence detected: `Cy`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_ble_during_visit_counts_only_at_cleanup(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()  # the arrival pauses presence and queues the cleanup
    house.advance(timedelta(seconds=1))
    house.hear_tags("Bo")  # heard while presence is paused, so the listener drops it
    house.tags_answer("Bo")  # Bo's tag answers the cleanup's probe
    house.run_all_jobs()

    assert house.commands() == [("LAMP", "on"), ("DEN", "on")]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `Bo`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_visit_with_patio_door_open_skips_shutdown(house):
    house.do(status(config.devices.Sensor.PATIO, Attribute.CONTACT, OPEN))
    house.advance(timedelta(seconds=30))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_all_jobs()

    assert house.commands() == [("LAMP", "on"), ("DEN", "on")]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Running `Silence`",
                "Trigger sensor off: skip (patio door open)",
            ],
        ),
    ]


def test_visit_with_only_ann_home_resumes(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.tags_answer("Ann")  # Ann's tag answers the cleanup's probe; nothing is heard during the visit
    house.run_all_jobs()

    assert house.commands() == [
        ("LAMP", "on"),  # the Day window
        ("DEN", "on"),
        ("LAMP", "on"),  # Resume
        ("DEN", "on"),
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `Ann`",
                "Running `Resume`",
                "Trigger sensor off: skip (Ann home)",
            ],
        ),
    ]


def test_sensor_drives_ac_react_lines_in_visit(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.run_all_jobs()
    house.commands()
    house.advance(timedelta(minutes=1))

    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))  # the arrival cools the AC
    house.run_ready_jobs()
    house.advance(timedelta(seconds=60))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))  # the clear switches it off
    house.run_ready_jobs()
    house.advance(timedelta(seconds=60))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))  # the next arrival cools it again
    house.run_ready_jobs()

    cool = AcState(power="on", mode=AcMode.COOL, fan_mode="low", temperature=75)
    assert house.commands() == [
        ("LAMP", "on"),  # the Day window
        ("DEN", "on"),
        ("LAMP", "on"),  # the arrival reacts
        ("DEN", "on"),
        ("BEDROOM", cool),
        ("LAMP", "off"),  # the inside routine
        ("DEN", "off"),
        ("BEDROOM", AcState(power="off")),  # the clear react
        ("LAMP", "on"),  # the next arrival's Day window
        ("DEN", "on"),
        ("LAMP", "on"),  # its reacts
        ("DEN", "on"),
        ("BEDROOM", cool),
    ]
    assert house.log_rows()[0] == (
        "entrance",
        "Entrance sensor triggered",
        [
            "Applying `Day` rules",
            "Running `Lamp on at arrival`",
            "Running `Living room on at arrival`",
            "Running `AC cool on arrival`",
            "Running `Entrance Off`",
            "Running `AC off on clear`",
            "Applying `Day` rules",
            "Running `Lamp on at arrival`",
            "Running `Living room on at arrival`",
            "Running `AC cool on arrival`",
        ],
    )


def test_rescan_during_visit_gets_own_row(house):
    house.press_rescan(network=("Cy",))
    house.advance(timedelta(minutes=1))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()  # the cleanup stays queued, so the visit is still open
    house.advance(timedelta(seconds=30))
    house.press_rescan(network=("Cy",))

    assert house.log_rows()[0] == ("manual", "Presence rescan", ["Presence lost: `Cy`", "Presence detected: `Cy`"])


def test_expire_during_visit_gets_own_row(house):
    house.press_rescan(network=("Cy",))
    house.advance(timedelta(minutes=1))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()
    house.advance(timedelta(seconds=30))
    house.press_expire("Cy")

    assert house.log_rows()[0] == ("manual", "Presence expired: `Cy`", ["Presence lost: `Cy`"])


def test_checkin_during_visit_gets_own_row(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()
    house.advance(timedelta(seconds=30))
    house.press_checkin("Cy")

    assert house.log_rows()[0] == ("manual", "Presence checked in: `Cy`", ["Presence detected: `Cy`"])
