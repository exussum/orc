from unittest.mock import patch

from orc import api


def test_a_door_battery_crossing_into_critical_is_pushed_once(house):
    house.report("FRONT_DOOR", "battery", 50)
    with patch.object(api, "_schedule_push") as push:
        house.report("FRONT_DOOR", "battery", 5)  # crosses into critical: pushed
        house.report("FRONT_DOOR", "battery", 4)  # still critical: no second push
        house.drain_job_queue()

    assert [call.args[:2] for call in push.call_args_list] == [("[System 01/01]", "Low battery on FRONT_DOOR (CRITICAL)")]
    assert house.log_rows() == [
        ("system", "Low battery on `FRONT_DOOR` (CRITICAL)", []),
    ]


def test_a_battery_report_during_a_walk_in_nests_and_flags_the_entry(house):
    house.report("FRONT_DOOR", "battery", 50)
    house.report("ENTRANCE_SENSOR", "motion", "inactive")
    house.drain_job_queue()
    house.commands()

    house.report("ENTRANCE_SENSOR", "motion", "active")  # the walk-in opens its row and is not cleaned up yet
    house.run_ready_jobs()
    with patch.object(api, "_schedule_push") as push:
        house.report("FRONT_DOOR", "battery", 5)  # the battery line stays out of the walk-in's row
        house.run_ready_jobs()  # the cleanup stays queued

    assert [call.args[:2] for call in push.call_args_list] == [("[System 01/01]", "Low battery on FRONT_DOOR (CRITICAL)")]
    assert house.log_rows() == [
        ("system", "Low battery on `FRONT_DOOR` (CRITICAL)", []),
        (
            "entrance",
            "Entrance sensor triggered",
            [
                "Applying `Day` rules",
                "`ENTRANCE_SENSOR` active → set `BEDROOM_LAMP` on",
                "`ENTRANCE_SENSOR` active → set `LIVING_ROOM` on",
                "`ENTRANCE_SENSOR` active → set `LIVING_ROOM_AC` cool:low:75",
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
    house.report("LIVING_ROOM_REMOTE", "battery", 20)
    with patch.object(api, "_schedule_push") as push:
        house.report("LIVING_ROOM_REMOTE", "battery", 10)
        house.drain_job_queue()

    assert [call.args[:2] for call in push.call_args_list] == [("[System 01/01]", "Low battery on LIVING_ROOM_REMOTE (CRITICAL)")]
    assert house.log_rows() == [("system", "Low battery on `LIVING_ROOM_REMOTE` (CRITICAL)", [])]
