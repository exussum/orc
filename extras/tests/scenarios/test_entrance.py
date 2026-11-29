from datetime import UTC, datetime, timedelta

from orc.model import AcMode, AcState

NOON = datetime(2024, 1, 1, 17, tzinfo=UTC)  # 12:00 America/New_York, the configured tz
LATE = datetime(2024, 1, 2, 4, tzinfo=UTC)  # 23:00 America/New_York


def test_arrival_in_daytime_runs_day_window(house):
    house.at(NOON)
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # the cleanup finds nobody home and applies the shutdown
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
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.drain_job_queue()

    assert house.commands() == [
        (("LIVING_ROOM", "stop"),),  # the night window only silences the Chromecast
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # the cleanup's shutdown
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
    house.report("ENTRANCE_SENSOR", "motion", "inactive")
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # the inside routine
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # then the cleanup's shutdown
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
    house.lan_sees("Alice")
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.drain_job_queue()

    assert house.present() == {"Alice"}
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `Alice`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_two_sensor_triggers_make_two_log_rows(house):
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.drain_job_queue()
    house.advance(timedelta(minutes=1))
    house.report("ENTRANCE_SENSOR", "motion", "inactive")
    house.drain_job_queue()

    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Running `Entrance Off`",
                "`ENTRANCE_SENSOR` inactive → set `LIVING_ROOM_AC` off",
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
    house.lan_sees("Alice")
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.run_next_job()  # the arrival runs and queues the cleanup
    house.advance(timedelta(seconds=60))  # the sensor clears a minute later, before the cleanup runs
    house.report("ENTRANCE_SENSOR", "motion", "inactive")
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the Day window
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # the inside routine
        (("LIVING_ROOM_AC", AcState(power="off")),),  # the sensor's clear react
        (("LIVING_ROOM", "stop"),),  # the cleanup finds Alice home: Silence
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Running `Entrance Off`",
                "`ENTRANCE_SENSOR` inactive → set `LIVING_ROOM_AC` off",
                "Presence detected: `Alice`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_ble_during_visit_counts_only_at_cleanup(house):
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.run_next_job()  # the arrival pauses presence and queues the cleanup
    house.advance(timedelta(seconds=1))
    house.ble_hears("Rex")  # heard while presence is paused, so the listener drops it
    house.probe_answers("Rex")  # Rex's tag answers the cleanup's probe
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the Day window
        (("LIVING_ROOM", "stop"),),  # the cleanup's probe finds Rex: Silence
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `Rex`",
                "Running `Silence`",
                "Trigger sensor off: skip (people present)",
            ],
        ),
    ]


def test_visit_with_patio_door_open_skips_shutdown(house):
    house.report("PATIO_DOOR", "contact", "open")
    house.advance(timedelta(seconds=30))
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the Day window
        (("LIVING_ROOM", "stop"),),  # the open door skips the shutdown: Silence
    ]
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


def test_visit_with_only_zach_home_resumes(house):
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.probe_answers("zach")  # zach's tag answers the cleanup's probe; nothing is heard during the visit
    house.drain_job_queue()

    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the Day window
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # Resume
    ]
    assert house.log_rows() == [
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "Presence detected: `zach`",
                "Running `Resume`",
                "Trigger sensor off: skip (zach home)",
            ],
        ),
    ]


def test_sensor_drives_ac_react_lines_in_visit(house):
    house.report("ENTRANCE_SENSOR", "motion", "inactive")
    house.drain_job_queue()
    house.commands()
    house.advance(timedelta(minutes=1))

    house.report("ENTRANCE_SENSOR", "motion", "active")  # the arrival cools the AC
    house.run_ready_jobs()
    house.advance(timedelta(seconds=60))
    house.report("ENTRANCE_SENSOR", "motion", "inactive")  # the clear switches it off
    house.run_ready_jobs()
    house.advance(timedelta(seconds=60))
    house.report("ENTRANCE_SENSOR", "motion", "active")  # the next arrival cools it again
    house.run_ready_jobs()

    cool = AcState(power="on", mode=AcMode.COOL, fan_mode="low", temperature=75)
    arrival_reacts = (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on"), ("LIVING_ROOM_AC", cool))
    assert house.commands() == [
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the Day window
        arrival_reacts,
        (("BEDROOM_LAMP", "off"), ("LIVING_ROOM", "off")),  # the inside routine
        (("LIVING_ROOM_AC", AcState(power="off")),),  # the clear react
        (("BEDROOM_LAMP", "on"), ("LIVING_ROOM", "on")),  # the next arrival's Day window
        arrival_reacts,
    ]
    assert house.log_rows()[0] == (
        "entrance",
        "Entrance sensor triggered",
        [
            "Applying `Day` rules",
            "`ENTRANCE_SENSOR` active → set `BEDROOM_LAMP` on",
            "`ENTRANCE_SENSOR` active → set `LIVING_ROOM` on",
            "`ENTRANCE_SENSOR` active → set `LIVING_ROOM_AC` cool:low:75",
            "Running `Entrance Off`",
            "`ENTRANCE_SENSOR` inactive → set `LIVING_ROOM_AC` off",
            "Applying `Day` rules",
            "`ENTRANCE_SENSOR` active → set `BEDROOM_LAMP` on",
            "`ENTRANCE_SENSOR` active → set `LIVING_ROOM` on",
            "`ENTRANCE_SENSOR` active → set `LIVING_ROOM_AC` cool:low:75",
        ],
    )


def test_rescan_during_visit_gets_own_row(house):
    house.rescan(lan=("Alice",))
    house.advance(timedelta(minutes=1))
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.run_ready_jobs()  # the cleanup stays queued, so the visit is still open
    house.advance(timedelta(seconds=30))
    house.rescan(lan=("Alice",))

    assert house.log_rows()[0] == ("manual", "Presence rescan", ["Presence lost: `Alice`", "Presence detected: `Alice`"])


def test_expire_during_visit_gets_own_row(house):
    house.rescan(lan=("Alice",))
    house.advance(timedelta(minutes=1))
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.run_ready_jobs()
    house.advance(timedelta(seconds=30))
    house.expire("Alice")

    assert house.log_rows()[0] == ("manual", "Presence expired: `Alice`", ["Presence lost: `Alice`"])


def test_checkin_during_visit_gets_own_row(house):
    house.report("ENTRANCE_SENSOR", "motion", "active")
    house.run_ready_jobs()
    house.advance(timedelta(seconds=30))
    house.checkin("Alice")

    assert house.log_rows()[0] == ("manual", "Presence checked in: `Alice`", ["Presence detected: `Alice`"])
