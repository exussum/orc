from datetime import datetime

from orc_engine import model as em

from orc import api, config
from orc import model as m
from orc.model import AcMode, AcState
from tests.harness.simulator import ACTIVE, INACTIVE, OPEN, Attribute, Log, Set, status


def test_day_visit_lights_off_when_nobody_home(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log, Set) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Set("12:00", "LAMP", "on"),
            Set("12:00", "DEN", "on"),
            Log("12:12", "entrance", "Snapshot for `entrance_sensor` until 13:02: 💡 1 · 🔊 0"),
            Set("12:12", "LAMP", "off"),  # the cleanup finds nobody home and applies the shutdown
            Set("12:12", "DEN", "off"),
            Log("12:12", "entrance", "Trigger sensor off: applying OFF"),
            Log("12:12", "entrance", "Entrance motion with nobody tracked before or after"),
        ],
        [Log("12:10", "react", "Running `Lamp off after desk`")],
        [Set("12:10", "DEN", "off")],
    ]


def test_night_visit_stops_music(house):
    house.at(datetime(2024, 1, 1, 23, tzinfo=config.settings.tz))
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log, Set) == [
        [
            Log("23:00", "entrance", "Entrance sensor triggered"),
            Log("23:00", "entrance", "Applying `Night` rules"),
            Set("23:00", "KITCHEN", "stop"),
            Log("23:12", "entrance", "Snapshot for `entrance_sensor` until 00:02: 💡 0 · 🔊 0"),
            Set("23:12", "LAMP", "off"),
            Set("23:12", "DEN", "off"),
            Log("23:12", "entrance", "Trigger sensor off: applying OFF"),
            Log("23:12", "entrance", "Entrance motion with nobody tracked before or after"),
        ]
    ]


def test_motion_clear_shuts_down_after_12_min(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log, Set) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Running `Entrance Off`"),
            Set("12:00", "LAMP", "off"),
            Set("12:00", "DEN", "off"),
            Log("12:12", "entrance", "Snapshot for `entrance_sensor` until 13:02: 💡 0 · 🔊 0"),
            Set("12:12", "LAMP", "off"),
            Set("12:12", "DEN", "off"),
            Log("12:12", "entrance", "Trigger sensor off: applying OFF"),
            Log("12:12", "entrance", "Entrance motion with nobody tracked before or after"),
        ]
    ]


def test_visit_skips_shutdown_if_someone_home(house):
    house.on_network("Cy")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Log("12:12", "entrance", "Presence detected: `Cy`"),
            Log("12:12", "entrance", "Running `Silence`"),
            Log("12:12", "entrance", "Trigger sensor off: skip (people present)"),
        ],
        [Log("12:10", "react", "Running `Lamp off after desk`")],
    ]
    assert api.present_names() == {"Cy"}


def test_open_patio_door_skips_shutdown(house):
    house.do(status(config.devices.Sensor.PATIO, Attribute.CONTACT, OPEN))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log, Set) == [
        [
            Log("12:01", "entrance", "Entrance sensor triggered"),
            Log("12:01", "entrance", "Applying `Day` rules"),
            Set("12:01", "LAMP", "on"),
            Set("12:01", "DEN", "on"),
            Log("12:11", "react", "Running `Lamp off after desk`"),
            Set("12:11", "DEN", "off"),
            Log("12:13", "entrance", "Running `Silence`"),
            Set("12:13", "KITCHEN", "stop"),
            Log("12:13", "entrance", "Trigger sensor off: skip (patio door open)"),
        ]
    ]


def test_visit_leaves_lights_on_if_only_ann_home(house):
    house.tags_answer("Ann")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)  # Ann's tag answers the cleanup's probe; nothing is heard during the visit

    assert house.rows(Log, Set) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Set("12:00", "LAMP", "on"),
            Set("12:00", "DEN", "on"),
            Log("12:12", "entrance", "Presence detected: `Ann`"),
            Log("12:12", "entrance", "Running `Resume`"),
            Set("12:12", "LAMP", "on"),
            Set("12:12", "DEN", "on"),
            Log("12:12", "entrance", "Trigger sensor off: skip (Ann home)"),
        ],
        [Log("12:10", "react", "Running `Lamp off after desk`")],
        [Set("12:10", "DEN", "off")],
    ]


def test_tag_answering_cleanup_skips_shutdown(house):
    house.tags_answer("Bo")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.hear_tags("Bo")  # presence is paused, so the listener drops it
    house.wait(minutes=11)  # Bo's tag answers the cleanup's probe

    assert house.rows(Log, Set) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Set("12:00", "LAMP", "on"),
            Set("12:00", "DEN", "on"),
            Log("12:12", "entrance", "Presence detected: `Bo`"),
            Log("12:12", "entrance", "Running `Silence`"),
            Set("12:12", "KITCHEN", "stop"),
            Log("12:12", "entrance", "Trigger sensor off: skip (people present)"),
        ],
        [Log("12:10", "react", "Running `Lamp off after desk`")],
        [Set("12:10", "DEN", "off")],
    ]


def test_visit_after_12_min_cleanup_gets_own_row(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=13)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Log("12:12", "entrance", "Snapshot for `entrance_sensor` until 13:02: 💡 1 · 🔊 0"),
            Log("12:12", "entrance", "Trigger sensor off: applying OFF"),
            Log("12:12", "entrance", "Entrance motion with nobody tracked before or after"),
        ],
        [Log("12:10", "react", "Running `Lamp off after desk`")],
        [
            Log("12:13", "entrance", "Entrance sensor triggered"),
            Log("12:13", "entrance", "Running `Entrance Off`"),
            Log("12:13", "react", "Running `AC off on clear`"),
            Log("12:25", "entrance", "Trigger sensor off: applying OFF"),
            Log("12:25", "entrance", "Entrance motion with nobody tracked before or after"),
        ],
    ]


def test_motion_after_shutdown_resumes_music(house):
    kitchen = m.Devices(config.devices.Chromecast.KITCHEN)
    house.hear_tags("Bo")
    house.do(em.Command(kitchen, 40))
    house.wait(minutes=1)
    house.do(em.Command(kitchen, m.Playback.PLAYING))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=20)  # Bo has left, so the cleanup shuts down, keeping a snapshot for 50 minutes
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()

    [*_, visit] = house.rows(Set)
    assert [each for each in visit if each.device == "KITCHEN"] == [Set("12:23", "KITCHEN", 40), Set("12:23", "KITCHEN", "resume")]
    assert "Entrance Cleanup" in [job.name for job in house.waiting(m.Queue.ADHOC)]


def test_clear_during_visit_joins_its_row(house):
    house.on_network("Cy")
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=12)

    assert house.rows(Log, Set) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Applying `Day` rules"),
            Set("12:00", "LAMP", "on"),
            Set("12:00", "DEN", "on"),
            Log("12:01", "entrance", "Running `Entrance Off`"),
            Set("12:01", "LAMP", "off"),
            Set("12:01", "DEN", "off"),
            Log("12:01", "react", "Running `AC off on clear`"),
            Set("12:01", "BEDROOM", AcState(power="off")),
            Log("12:13", "entrance", "Presence detected: `Cy`"),
            Log("12:13", "entrance", "Running `Silence`"),
            Set("12:13", "KITCHEN", "stop"),
            Log("12:13", "entrance", "Trigger sensor off: skip (people present)"),
        ]
    ]


def test_react_ac_follows_motion_during_visit(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=13)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.run_ready_jobs()

    cool = AcState(power="on", mode=AcMode.COOL, fan_mode="low", temperature=75)
    [*_, visit] = house.rows(Log, Set)
    assert visit == [
        Log("12:13", "entrance", "Entrance sensor triggered"),
        Log("12:13", "entrance", "Applying `Day` rules"),
        Set("12:13", "LAMP", "on"),
        Set("12:13", "DEN", "on"),
        Log("12:13", "react", "Running `Lamp on at arrival`"),
        Log("12:13", "react", "Running `Living room on at arrival`"),
        Log("12:13", "react", "Running `AC cool on arrival`"),
        Set("12:13", "LAMP", "on"),
        Set("12:13", "DEN", "on"),
        Set("12:13", "BEDROOM", cool),
        Log("12:14", "entrance", "Running `Entrance Off`"),
        Set("12:14", "LAMP", "off"),
        Set("12:14", "DEN", "off"),
        Log("12:14", "react", "Running `AC off on clear`"),
        Set("12:14", "BEDROOM", AcState(power="off", mode=AcMode.COOL, fan_mode="low", temperature=75)),
        Log("12:15", "entrance", "Applying `Day` rules"),
        Set("12:15", "LAMP", "on"),
        Set("12:15", "DEN", "on"),
        Log("12:15", "react", "Running `Lamp on at arrival`"),
        Log("12:15", "react", "Running `Living room on at arrival`"),
        Log("12:15", "react", "Running `AC cool on arrival`"),
        Set("12:15", "LAMP", "on"),
        Set("12:15", "DEN", "on"),
        Set("12:15", "BEDROOM", cool),
    ]


def test_rescan_during_visit_gets_own_row(house):
    house.on_network("Cy")
    house.press_rescan()
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.press_rescan()  # the cleanup is still queued, so the visit is still open

    assert house.rows(Log) == [
        [Log("12:00", "manual", "Presence rescan"), Log("12:00", "manual", "Presence detected: `Cy`")],
        [Log("12:01", "entrance", "Entrance sensor triggered"), Log("12:01", "entrance", "Applying `Day` rules")],
        [
            Log("12:02", "manual", "Presence rescan"),
            Log("12:02", "manual", "Presence lost: `Cy`"),
            Log("12:02", "manual", "Presence detected: `Cy`"),
        ],
    ]


def test_expire_during_visit_gets_own_row(house):
    house.on_network("Cy")
    house.press_rescan()
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.press_expire("Cy")

    assert house.rows(Log) == [
        [Log("12:00", "manual", "Presence rescan"), Log("12:00", "manual", "Presence detected: `Cy`")],
        [Log("12:01", "entrance", "Entrance sensor triggered"), Log("12:01", "entrance", "Applying `Day` rules")],
        [Log("12:02", "manual", "Presence expired: `Cy`"), Log("12:02", "manual", "Presence lost: `Cy`")],
    ]


def test_checkin_survives_visit(house):
    house.press_checkin("Cy")
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=12)

    [_, visit, _] = house.rows(Log)
    assert visit == [
        Log("12:01", "entrance", "Entrance sensor triggered"),
        Log("12:01", "entrance", "Applying `Day` rules"),
        Log("12:13", "entrance", "Running `Silence`"),
        Log("12:13", "entrance", "Trigger sensor off: skip (people present)"),
    ]
    assert api.present_names() == {"Cy"}


def test_checkin_during_visit_gets_own_row(house):
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.press_checkin("Cy")

    assert house.rows(Log) == [
        [Log("12:00", "entrance", "Entrance sensor triggered"), Log("12:00", "entrance", "Applying `Day` rules")],
        [Log("12:01", "manual", "Presence checked in: `Cy`"), Log("12:01", "manual", "Presence detected: `Cy`")],
    ]
