from orc_extras.yolink.plugins import STATE_DRY, STATE_WET

from orc import api, config
from orc import model as m
from tests.harness.simulator import Log, Push, Set, status


def test_sink_leak_alerts_at_full_volume(house):
    house.do(status(config.devices.Leak.SINK, "state", STATE_WET))
    house.run_ready_jobs()

    assert house.events() == [
        Log("12:00", "plugin", "Water detected in `Sink`"),
        Set("12:00", "DESK", 100),
        Set("12:00", "KITCHEN", m.AlertVideo(api.alert_video("Water detected in Sink"))),
        Set("12:00", "DESK", m.Speak("Water detected in Sink")),
        Push("12:00", "plugin", "Water detected in Sink"),
    ]


def test_dried_leak_is_logged_once(house):
    house.do(status(config.devices.Leak.SINK, "state", STATE_WET))
    house.wait(minutes=5)
    house.do(status(config.devices.Leak.SINK, "state", STATE_DRY))
    house.wait(minutes=60)

    assert house.events(Log, Push) == [
        Log("12:00", "plugin", "Water detected in `Sink`"),
        Push("12:00", "plugin", "Water detected in Sink"),
        Log("12:05", "plugin", "Water cleared in `Sink`"),
        Push("12:05", "plugin", "Water cleared in Sink"),
    ]
