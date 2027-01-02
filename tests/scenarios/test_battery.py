from datetime import timedelta

from orc_extras.sim.simulator import ACTIVE, INACTIVE, Attribute, Log, Push, status

from orc import config
from tests.harness import NOON


def test_sensor_critical_is_pushed_once(house):
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 50))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 5))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 4))
    house.run_ready_jobs()

    assert house.events(Log, Push) == [
        Log("12:01", "system", "Low battery on `FRONT` (CRITICAL)"),
        Push("12:01", "system", "Low battery on FRONT (CRITICAL)"),
    ]


def test_critical_during_visit_gets_own_row(house):
    house.at(NOON - timedelta(minutes=1))
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 50))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, INACTIVE))
    house.wait(minutes=13)
    house.do(status(config.devices.Sensor.HALL, Attribute.MOTION, ACTIVE))
    house.wait(minutes=1)
    house.do(status(config.devices.Sensor.FRONT, Attribute.BATTERY, 5))
    house.run_ready_jobs()

    assert house.rows(Log, Push) == [
        [
            Log("12:00", "entrance", "Entrance sensor triggered"),
            Log("12:00", "entrance", "Running `Entrance Off`"),
            Log("12:12", "entrance", "Snapshot for `entrance_sensor` until 13:02: 💡 0 · 🔊 0"),
            Log("12:12", "entrance", "Trigger sensor off: applying OFF"),
            Log("12:12", "entrance", "Entrance motion with nobody tracked before or after"),
            Push("12:12", "entrance", "Entrance motion with nobody tracked before or after"),
        ],
        [
            Log("12:13", "entrance", "Entrance sensor triggered"),
            Log("12:13", "entrance", "Applying `Day` rules"),
            Log("12:13", "react", "Running `Lamp on at arrival`"),
            Log("12:13", "react", "Running `Living room on at arrival`"),
            Log("12:13", "react", "Running `AC cool on arrival`"),
        ],
        [Log("12:14", "system", "Low battery on `FRONT` (CRITICAL)")],
        [Push("12:14", "system", "Low battery on FRONT (CRITICAL)")],
    ]


def test_remote_critical_is_pushed(house):
    house.do(status(config.devices.Button.REMOTE, Attribute.BATTERY, 20))
    house.wait(minutes=1)
    house.do(status(config.devices.Button.REMOTE, Attribute.BATTERY, 10))
    house.run_ready_jobs()

    assert house.events(Log, Push) == [
        Log("12:01", "system", "Low battery on `REMOTE` (CRITICAL)"),
        Push("12:01", "system", "Low battery on REMOTE (CRITICAL)"),
    ]
