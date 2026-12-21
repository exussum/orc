import hashlib
import threading
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, call, create_autospec, patch
from uuid import UUID

import orc_queue as oq
import pytest
import time_machine
from orc_engine import model as em

from orc import alerts, api, config, plugins
from orc import model as m
from orc.dal import broker, net, push, sqlite
from orc.dal.findhub import stub as findhub_stub
from orc.dal.push import stub as push_stub
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound, runner
from orc.interfaces.web import group_log
from orc.log import ActiveThread, ActiveTrigger
from tests.harness import AC, USB, Chromecast, Light, Presence, Sensor, manual_coordinator, queued, render

Light._sort = 0
Chromecast._sort = 1

FUTURE = datetime(2100, 1, 1, tzinfo=config.settings.tz)
EXTERNAL_EVENT = m.Broker("external", origin="hubitat", log_source=m.LogSource.EXTERNAL)
NOTIFY = m.Trigger("notify", log_source=m.LogSource.SYSTEM)
TRIGGER = m.Trigger("test", log_source=m.LogSource.SYSTEM)
PAST = datetime(2000, 1, 1, tzinfo=config.settings.tz)
X, Y = UUID(int=1), UUID(int=2)


@pytest.fixture
def fake_lan():
    class FakeSniffer:
        def __init__(self, *a, **k):
            self.results = [net.Ether() / net.ARP(op=2, psrc="10.0.0.2")]

        def start(self): ...
        def stop(self, *a, **k): ...

    with patch.object(net, "AsyncSniffer", FakeSniffer), patch.object(net, "sendp"):
        yield


@pytest.fixture
def push_provider():
    provider = create_autospec(push_stub)
    with patch.object(config, "providers", config.providers._replace(push=provider)):
        yield provider


def _cmd(what, value):
    return em.Command(m.Devices(what), value)


@pytest.fixture
def snapshot_commands():
    return (em.Command(m.Devices(Light.KITCHEN), m.ON), em.Command(m.Devices(Light.DEN), m.OFF))


@pytest.fixture
def elapsed_schedule():
    def install(rule, id):
        past = datetime(2026, 1, 5, 8, tzinfo=config.settings.tz)
        return patch.object(api, "get_schedule", return_value=[(past, m.ThemeEntry(time(8, 0), rule, id))])

    return install


@pytest.fixture
def system_snapshot(snapshot_commands):
    api._ctx.engine.save_snapshot(api.ORC_SYSTEM_SNAPSHOT, m.SnapShot(routine=snapshot_commands, end=FUTURE))


def _rows():
    return [(render(row.head.text), [render(child.text) for child in row.children]) for row in group_log(api.context().log.lines())]


@pytest.fixture
def push_subscriptions():
    def build(names):
        return [m.PushSubscription(f"https://push.example/{name}", "public-key", "auth-secret") for name in names]

    return build


def test_restore_with_snap(command_dispatch, snapshot_commands):
    api._ctx.engine.save_snapshot("test", m.SnapShot(routine=snapshot_commands, end=FUTURE))
    api.restore_scene("test", ())
    assert command_dispatch.call_args_list == [call(snapshot_commands, force=True)]


def test_restore_without_snap(command_dispatch, snapshot_commands):
    api.restore_scene("test", snapshot_commands)
    assert command_dispatch.call_args_list == [call(snapshot_commands, force=True)]


def test_restore_drops_expired_snap(command_dispatch, snapshot_commands):
    api._ctx.engine.save_snapshot("test", m.SnapShot(routine=snapshot_commands, end=PAST))
    api.restore_scene("test", snapshot_commands)
    assert command_dispatch.call_args_list == [call(snapshot_commands, force=True)]
    assert not api._ctx.engine.snapshots()


@patch("orc.dal.broker.stub.command")
class TestIntercepts:
    def test_system_cmd_overwrites_snap(self, update_light, system_snapshot):
        command = em.Command(m.Devices(Light.DEN), m.ON, tag=em.Always())

        api.dispatch((command,))
        api.dispatch((command,))

        assert api._ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (
            em.Command(m.Devices(Light.KITCHEN), m.ON),
            em.Command(m.Devices(Light.DEN), m.ON, tag=em.Always()),
        )
        assert update_light.call_args_list == [call(Light.DEN, m.ON), call(Light.DEN, m.ON)]

    def test_snap_update_add(self, update_light, system_snapshot):
        command = em.Command(m.Devices(Light.LAMP), m.ON, tag=em.Always())

        api.dispatch((command,))

        assert api._ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (
            em.Command(m.Devices(Light.KITCHEN), m.ON),
            em.Command(m.Devices(Light.DEN), m.OFF),
            command,
        )
        assert update_light.call_args_list == [call(Light.LAMP, m.ON)]

    def test_untagged_cmd_suppressed(self, update_light, system_snapshot):
        command = em.Command(m.Devices(Light.LAMP), m.ON)

        api.dispatch((command,))

        assert api._ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (
            em.Command(m.Devices(Light.KITCHEN), m.ON),
            em.Command(m.Devices(Light.DEN), m.OFF),
        )
        assert update_light.call_args_list == []

    def test_expired_snap_drops(self, update_light, snapshot_commands):
        command = em.Command(m.Devices(Light.LAMP), m.ON)

        api._ctx.engine.save_snapshot(api.ORC_SYSTEM_SNAPSHOT, m.SnapShot(routine=snapshot_commands, end=PAST))
        api.dispatch((command,))

        assert not api._ctx.engine.snapshots()
        assert update_light.call_args_list == [call(Light.LAMP, m.ON)]

    def test_unrelated_snap_no_suppress(self, update_light, snapshot_commands):
        command = em.Command(m.Devices(Light.LAMP), m.ON)

        api._ctx.engine.save_snapshot("entrance_sensor", m.SnapShot(routine=snapshot_commands, end=FUTURE))
        api.dispatch((command,))

        assert update_light.call_args_list == [call(Light.LAMP, m.ON)]

    def test_snap_bypassed(self, update_light, system_snapshot):
        command = em.Command(m.Devices(Light.LAMP), m.ON)

        api.dispatch((command,), force=True)

        assert api._ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (
            em.Command(m.Devices(Light.KITCHEN), m.ON),
            em.Command(m.Devices(Light.DEN), m.OFF),
        )
        assert update_light.call_args_list == [call(Light.LAMP, m.ON)]

    def test_force_off_unrecorded_resume_relights(self, update_light, system_snapshot):
        api.dispatch((em.Command(m.Devices(Light.KITCHEN), m.OFF),), force=True)

        assert api._ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (
            em.Command(m.Devices(Light.KITCHEN), m.ON),
            em.Command(m.Devices(Light.DEN), m.OFF),
        )

        api.restore_scene(api.ORC_SYSTEM_SNAPSHOT, ())

        assert update_light.call_args_list == [
            call(Light.KITCHEN, m.OFF),  # the deliberate off
            call(Light.KITCHEN, m.ON),  # resume undoes it
            call(Light.DEN, m.OFF),
        ]


def test_dispatch_usb_sets_volume():
    from orc.dal.audio import stub as audio_stub

    api.dispatch((em.Command(m.Devices(USB.DESK), 50),), force=True)

    assert audio_stub._volumes == {USB.DESK: 50}


def test_dispatch_usb_plays_alert_path():
    from orc.dal.audio import stub as audio_stub

    api.dispatch((em.Command(m.Devices(USB.DESK), "/tmp/alert.wav"),), force=True)

    assert audio_stub._alerted == ["/tmp/alert.wav"]


def test_back_on_sched_checks_then_replays():
    ctx = MagicMock()
    ctx.api = create_autospec(api)
    plugins.back_on_schedule(ctx, None)
    ctx.api.check_presence.assert_called_once_with()
    ctx.api.replay_day.assert_called_once_with(ctx.api.local_now.return_value)


def test_button_ad_hoc_snap(ctx, config_ad_hoc, command_dispatch, light_capture):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), snapshot=timedelta(hours=3))
    captured = (em.Command(m.Devices(Light.KITCHEN), m.ON),)
    light_capture.return_value = captured
    with config_ad_hoc({"r": action}):
        ActiveTrigger.set(m.Button("1", log_source=m.LogSource.EXTERNAL))
        api.run_action("r")
    snap = ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT]
    assert snap.routine == captured
    assert snap.end > api.local_now()
    command_dispatch.assert_called_once_with(action.commands, force=True)


def test_button_snap_pauses_and_captures_casts(ctx, config_ad_hoc, command_dispatch, light_capture):
    from orc.dal.chromecast import stub as chromecast_stub

    cast = m.Devices(Chromecast.KITCHEN)
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON), em.Command(cast, m.STOP)), snapshot=timedelta(hours=3))
    lights = (em.Command(m.Devices(Light.KITCHEN), m.ON),)
    devices = (em.Command(cast, 40), em.Command(cast, m.RESUME))
    light_capture.return_value = lights
    chromecast_stub._volumes[Chromecast.KITCHEN] = 40
    chromecast_stub._content[Chromecast.KITCHEN] = "song"
    with config_ad_hoc({"r": action}):
        ActiveTrigger.set(m.Button("1", log_source=m.LogSource.EXTERNAL))
        api.run_action("r")
    assert ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine == (*lights, *devices)
    command_dispatch.assert_called_once_with((action.commands[0], em.Command(cast, m.PAUSE)), force=True)


def test_pause_not_stop_changes_only_cast_stop():
    cast, light = m.Devices(Chromecast.KITCHEN), m.Devices(Light.KITCHEN)
    commands = (em.Command(cast, m.STOP), em.Command(cast, 30), em.Command(light, m.OFF), em.Command(cast, m.RESUME))
    assert api._pause_not_stop(commands) == (em.Command(cast, m.PAUSE), *commands[1:])


def test_snap_counts_lights_and_sounds():
    cast = m.Devices(Chromecast.KITCHEN)
    commands = (
        em.Command(m.Devices(Light.KITCHEN), 40),
        em.Command(m.Devices(Light.DEN), m.OFF),
        em.Command(m.Devices(Light.LAMP), m.ON),
        em.Command(cast, 30),
        em.Command(cast, m.RESUME),
    )
    assert api.snapshot_counts(commands) == (2, 1)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (m.SoundState(what=None, content="song", volume=40, playback=m.Playback.PLAYING), (40, m.RESUME)),
        (m.SoundState(what=None, content="song", volume=40, playback=m.Playback.PAUSED), (40,)),
        (m.SoundState(what=None, content=None, volume=25, playback=m.Playback.STOPPED), (25,)),
        (m.SoundState(what=None, content=None, volume=0), ()),
    ],
)
def test_capture_sounds_keeps_volume_and_play(state, expected):
    with patch.object(api, "sound_states", return_value=(replace(state, what=Chromecast.KITCHEN),)):
        captured = api.capture_sounds()
    assert captured == tuple(em.Command(m.Devices(Chromecast.KITCHEN), value) for value in expected)


def test_capture_sounds_skips_usb():
    usb = m.SoundState(what=USB.DESK, content="song", volume=40, playback=m.Playback.PLAYING)
    with patch.object(api, "sound_states", return_value=(usb,)):
        assert api.capture_sounds() == ()


def test_sound_states_logs_and_skips_unreadable(caplog):
    usb = m.SoundState(what=USB.DESK, content="song", volume=40)

    def read(w):
        if w is Chromecast.KITCHEN:
            raise OSError("offline")
        return usb

    with patch.object(api, "_fetch_sound", side_effect=read):
        assert api.sound_states() == (usb,)
    assert f"could not read the state of {Chromecast.KITCHEN.name}" in caplog.text


def test_button_ad_hoc_snap_no_stack(ctx, config_ad_hoc, command_dispatch, light_capture):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), snapshot=timedelta(hours=3))
    reset = _routine("reset", "", em.Command(m.Devices(Light.KITCHEN), m.OFF))
    existing = (em.Command(m.Devices(Light.KITCHEN), m.ON),)
    snap = m.SnapShot(routine=existing, end=api.local_now() + timedelta(hours=1))
    ctx.engine.save_snapshot(api.ORC_SYSTEM_SNAPSHOT, snap)
    with config_ad_hoc({"r": action}, reset_config=reset):
        ActiveTrigger.set(m.Button("1", log_source=m.LogSource.EXTERNAL))
        api.run_action("r")
    # Existing snapshot is preserved (not popped, not overwritten) and no new one is taken.
    assert ctx.engine.snapshots()[api.ORC_SYSTEM_SNAPSHOT].routine is existing
    light_capture.assert_not_called()
    command_dispatch.assert_called_once_with((*reset.commands, *action.commands), force=True)


def test_dispatch_routes_ac_cmds_to_broker():
    with patch.object(config.providers.broker, "command") as command:
        api.dispatch(
            (em.Command(m.Devices(AC.BEDROOM), m.AcState(m.ON, m.AcMode.COOL, "low", temperature=75)),),
            force=True,
        )
        api.dispatch((em.Command(m.Devices(AC.BEDROOM), m.AcState(power=m.ON)),), force=True)
        api.dispatch((em.Command(m.Devices(AC.BEDROOM), m.AcState(power=m.OFF)),), force=True)
    assert command.call_args_list == [
        call(AC.BEDROOM, m.AcState(m.ON, m.AcMode.COOL, "low", temperature=75)),
        call(AC.BEDROOM, m.AcState(power=m.ON, mode="cool")),
        call(AC.BEDROOM, m.AcState(power=m.OFF)),
    ]


def test_capture_acs_reads_dev_cache():
    assert api.capture_acs() == (m.AcStatus(AC.BEDROOM, None),)
    with _ac(power="on", mode="cool", temperature=72.4):
        assert api.capture_acs() == (m.AcStatus(AC.BEDROOM, m.AcState(power="on", mode="cool", temperature=72.4)),)
    with _ac(power="on", mode="heat", temperature=72):
        assert api.capture_acs() == (m.AcStatus(AC.BEDROOM, m.AcState(power="on", mode="heat", temperature=72)),)


def test_ac_on_keeps_remembered_mode():
    with _ac(power="off", mode="dry", fan_mode="low", temperature=77):
        assert api.ac_command(AC.BEDROOM, m.AcState(power=m.ON)) == m.AcState(m.ON, "dry", "low", temperature=77)


def test_ac_on_without_mode_cools():
    assert api.ac_command(AC.BEDROOM, m.AcState(power=m.ON)) == m.AcState(m.ON, "cool")


def test_capture_acs_reads_off_unit():
    with _ac(power="off", mode="cool", temperature=72):
        assert api.capture_acs() == (m.AcStatus(AC.BEDROOM, m.AcState(power="off", mode="cool", temperature=72)),)


@pytest.mark.parametrize(
    ("attributes", "expected"),
    [
        ({"switch": "on", "level": "50"}, 50),
        ({"switch": "on"}, "on"),
        ({"switch": "off", "level": "50"}, "off"),
        (None, "off"),
    ],
)
def test_capture_lights_lists_all(attributes, expected):
    states = [m.DeviceState(m.Device(Light.KITCHEN.value, "lamp", "hubitat"), attributes, None)] if attributes else []
    with patch.object(broker, "snapshot", return_value=states):
        captured = {m.Devices(c.subject).one(): c.value for c in api.capture_lights()}
    assert captured[Light.KITCHEN] == expected
    assert set(captured) == set(Light)


def test_capture_sensors_reads_dev_cache():
    device = m.DeviceState(m.Device(Sensor.HALL.value, "living room sensor", "hubitat"), {"temperature": 70}, "2026-01-05 12:00:00")
    with patch.object(broker, "snapshot", return_value=[device]):
        assert api.capture_sensors() == [
            m.DeviceStatus(name="living room sensor", details={"temperature": 70, "last_activity": "2026-01-05 12:00:00"}),
            m.DeviceStatus(name=Sensor.PATIO.name, details={}),
            m.DeviceStatus(name=Sensor.FRONT.name, details={}),
        ]


def test_capture_sensors_lists_uncached():
    assert api.capture_sensors() == [m.DeviceStatus(name=member.name, details={}) for member in Sensor]


def test_dispatch_failure_joins_thread():
    with patch.object(config.providers.broker, "command", side_effect=RuntimeError("boom")), ActiveThread.open() as thread:
        api.dispatch((em.Command(m.Devices(Light.KITCHEN), m.ON),), force=True)
    assert [(render(line.text), line.thread) for line in api.context().log.lines()][0] == ("Dispatch failed for `KITCHEN`: boom", thread)


@pytest.mark.parametrize("kind, spoken_on", [("Chromecast", "chromecast"), ("USB", "audio")])
def test_dispatch_failure_announces_on_attention_kind(kind, spoken_on, monkeypatch):
    from orc.dal.audio import stub as audio_stub
    from orc.dal.chromecast import stub as chromecast_stub

    device = {"Chromecast": Chromecast.KITCHEN, "USB": USB.DESK}[kind]
    monkeypatch.setattr(config, "settings", config.settings._replace(attention_device=device))
    with patch.object(config.providers.broker, "command", side_effect=RuntimeError("boom")):
        api.dispatch((em.Command(m.Devices(Light.KITCHEN), m.ON),), force=True)

    if spoken_on == "chromecast":
        assert chromecast_stub._announced
        assert audio_stub._spoken == []
    else:
        assert audio_stub._spoken and chromecast_stub._announced == []


def test_dispatch_failure_announce_tries_twice(monkeypatch):
    monkeypatch.setattr(config, "settings", config.settings._replace(attention_device=USB.DESK))
    with (
        patch.object(config.providers.broker, "command", side_effect=RuntimeError("boom")),
        patch.object(config.providers.audio, "speak", side_effect=OSError("gone")) as speak,
    ):
        api.dispatch((em.Command(m.Devices(Light.KITCHEN), m.ON),), force=True)
    assert speak.call_count == 2


def test_dispatch_youtube_plays_stream(media_dir):
    with patch.object(config.providers.chromecast, "play") as play:
        api.dispatch((em.Command(m.Devices(Chromecast.KITCHEN), m.YouTubeId("abc")),), force=True)
    play.assert_called_once_with(Chromecast.KITCHEN, m.Stream("http://orc.test/media/abc.m4a", "Audio Stream"), "Audio Stream")


def test_dispatch_youtube_fetch_fail_skips_cast(media_dir):
    from orc.dal.chromecast import stub as chromecast_stub

    commands = (em.Command(m.Devices(Chromecast.KITCHEN), m.YouTubeId("abc")), em.Command(m.Devices(Light.KITCHEN), m.ON))
    with (
        patch.object(config.providers.chromecast, "download_youtube", side_effect=RuntimeError("boom")),
        patch.object(config.providers.broker, "command") as command,
    ):
        api.dispatch(commands, force=True)
    assert Chromecast.KITCHEN not in chromecast_stub._content
    command.assert_called_once_with(Light.KITCHEN, m.ON)
    assert "Dispatch failed for `KITCHEN`: boom" in [render(line.text) for line in api.context().log.lines()]


def test_dispatch_usb_speaks_state_error():
    from orc.dal.audio import stub as audio_stub

    api.dispatch((em.Command(m.Devices(USB.DESK), m.ON),), force=True)

    assert len(audio_stub._spoken) == 1
    assert "USB devices don't support state" in audio_stub._spoken[0]


def test_dispatch_presence_minutes_checks_in(ctx):
    api.dispatch((em.Command(m.Devices(Presence.ANN), 5),), force=True)

    [job] = ctx.scheduler.jobs(m.Queue.ADHOC)
    assert api.present_names() == {"Ann"}
    assert (job.id, job.name, job.payload) == ("presence-Ann", "Presence Expire", "Ann")


def test_presence_timer_expiry_drops_checkin():
    api.dispatch((em.Command(m.Devices(Presence.ANN), 5),), force=True)

    api._expire_presence_job("Ann", ctx=api.context())

    assert api.present_names() == set()


@pytest.mark.parametrize("state", [True, 0, -5, m.ON, m.OFF, m.STOP])
def test_dispatch_presence_rejects_other_state(state):
    api.dispatch((em.Command(m.Devices(Presence.ANN), state),), force=True)

    assert api.present_names() == set()
    assert (
        render(api.context().log.lines()[0].text)
        == f"Dispatch failed for `ANN`: Presence devices only take a number of minutes, got {state!r}"
    )


class TestRefreshTagKeys:
    @pytest.fixture(autouse=True)
    def alice_tag(self, monkeypatch):
        monkeypatch.setattr(config, "tags", (m.BleTag("Alice", "Alice Tag"),))

    def test_new_key_reaches_row_and_listener(self):
        with patch.object(net.presence, "set_key") as set_key:
            api.refresh_tag_keys()
        key = m.BleKey(b"Alice Tag".ljust(32, b"\0"), 0)
        assert sqlite.fetch_tags() == [m.Tag("Alice", key, None)]
        set_key.assert_called_once_with("Alice", key)
        assert [render(line.text) for line in api.context().log.lines()] == [
            "Tag key for `Alice` read from Find Hub: e595fa93 paired 1969-12-31 19:00:00"
        ]

    def test_unchanged_key_silent(self):
        api.refresh_tag_keys()
        api.context().log.clear()
        api.refresh_tag_keys()
        assert api.context().log.lines() == []

    def test_moved_pair_date_keeps_stored_key(self, monkeypatch):
        api.refresh_tag_keys()
        api.context().log.clear()
        key = m.BleKey(b"Alice Tag".ljust(32, b"\0"), 0)
        monkeypatch.setattr(findhub_stub, "identity_key", lambda device: m.BleKey(key.eik, 8293))
        api.refresh_tag_keys()
        assert sqlite.fetch_tags() == [m.Tag("Alice", key, None)]
        assert api.context().log.lines() == []

    def test_failed_lookup_logs_and_continues(self, monkeypatch):
        monkeypatch.setattr(findhub_stub, "identity_key", MagicMock(side_effect=RuntimeError("boom")))
        api.refresh_tag_keys()
        assert sqlite.fetch_tags() == []
        assert [render(line.text) for line in api.context().log.lines()] == ["Find Hub lookup failed for `Alice`: boom"]


class TestLog:
    def test_external_change_collapses(self):
        ActiveTrigger.set(m.Broker("1", origin="hubitat", log_source=m.LogSource.EXTERNAL))
        api.log_external(m.Status(m.Device("1", "lamp a", "hubitat"), "switch", "off", "on", m.Source.EXTERNAL))
        [line] = api.context().log.lines()
        assert m.Collapse() in line.metadata

    def test_external_change_joins_visit_thread(self):
        ActiveTrigger.set(m.Broker("1", origin="hubitat", log_source=m.LogSource.EXTERNAL))
        with ActiveThread.open() as thread:
            api.log_external(m.Status(m.Device("1", "lamp a", "hubitat"), "switch", "off", "on", m.Source.EXTERNAL))
        assert [line.thread for line in api.context().log.lines()] == [thread]

    def test_thread_line_notifies(self, ctx):
        ActiveTrigger.set(m.Trigger("x", id=X, log_source=m.LogSource.PLUGIN))
        with time_machine.travel(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False), ActiveThread.open():
            api.context().log.write(m.Text("later {a!c}", a="x"), notification=m.Notification(("calendar", "dentist")))
        [job] = queued(ctx, api._push_job)
        assert job.payload == (
            "plugin",
            "later x",
            m.Notification(("calendar", "dentist")),
            None,
        )

    def test_link_rides_push_as_given(self, ctx):
        notification = m.Notification(("calendar",), "https://meet.google.com/abc?x=1")
        with time_machine.travel(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False):
            api.context().log.write(m.Text.literal("standup"), notification=notification)
        [job] = queued(ctx, api._push_job)
        assert job.payload[2] == notification

    def test_greeted_sub_pushed_alone(self, ctx, push_provider, push_subscriptions):
        push_subscriptions = push_subscriptions("ab")
        ActiveTrigger.set(NOTIFY)
        api.subscribe_push(push_subscriptions[0])
        with time_machine.travel(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False):
            api.subscribe_push(push_subscriptions[1], greet=True)
        [job] = queued(ctx, api._push_job)
        assert job.payload == (
            "system",
            "Notifications enabled on this device",
            m.Notification(("greeting",)),
            (push_subscriptions[1],),
        )
        assert set(sqlite.fetch_push_subscriptions()) == set(push_subscriptions)

    def test_unsubscribe_drops_only_that_endpoint(self, push_subscriptions):
        push_subscriptions = push_subscriptions("ab")
        for subscription in push_subscriptions:
            api.subscribe_push(subscription)
        api.unsubscribe_push(push_subscriptions[0].endpoint)
        assert sqlite.fetch_push_subscriptions() == [push_subscriptions[1]]

    def test_push_reaches_subs_drops_gone(self, push_provider, push_subscriptions):
        push_subscriptions = push_subscriptions("abc")
        for subscription in push_subscriptions:
            api.subscribe_push(subscription)
        push_provider.send.side_effect = [None, push.Gone("b"), RuntimeError("boom")]
        api._push_job(("plugin", "Leak at kitchen", "leak", None), ctx=api._ctx)
        assert push_provider.send.call_args_list == [call(s, "plugin", "Leak at kitchen", "leak") for s in push_subscriptions]
        assert set(sqlite.fetch_push_subscriptions()) == {push_subscriptions[0], push_subscriptions[2]}
        assert [render(line.text) for line in api.context().log.lines()] == ["Push failed for `…xample/c`: boom"]


@pytest.mark.time_machine(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False)
class TestActiveOverride:
    OVERRIDE = m.ThemeOverride("vacation", date(2026, 1, 1), date(2026, 1, 10))

    @pytest.fixture(autouse=True)
    def theme_override(self):
        with patch.dict(config.themes, {"vacation": m.Theme("vacation", ())}):
            api.set_theme_override(*self.OVERRIDE)
            yield

    def test_no_override(self):
        api.clear_theme_override()
        assert api.active_theme_override(date(2026, 1, 5)) is None

    def test_active_in_window(self):
        assert api.active_theme_override(date(2026, 1, 5)) == self.OVERRIDE

    def test_active_on_start(self):
        assert api.active_theme_override(date(2026, 1, 1)) == self.OVERRIDE

    def test_active_on_end(self):
        assert api.active_theme_override(date(2026, 1, 10)) == self.OVERRIDE

    def test_inactive_before_window(self):
        assert api.active_theme_override(date(2025, 12, 31)) is None

    def test_inactive_after_window(self):
        assert api.active_theme_override(date(2026, 1, 11)) is None


@pytest.mark.time_machine(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False)
class TestWorkDayTheme:
    def test_trading_weekday_work_day(self):
        assert api.calculate_theme(date(2026, 1, 5)) == m.THEME_WORK_DAY

    def test_weekend_day_off(self):
        assert api.calculate_theme(date(2026, 1, 3)) == m.THEME_DAY_OFF

    def test_market_holiday_day_off(self):
        with patch.object(config.providers.holiday, "market_holiday", return_value=True):
            assert api.calculate_theme(date(2026, 1, 5)) == m.THEME_DAY_OFF

    @pytest.mark.parametrize("exc", [ConnectionError("down"), RuntimeError("feed error"), ValueError("bad json"), KeyError("date")])
    def test_failing_holiday_provider_means_work_day(self, exc):
        api.context().log.clear()
        ActiveTrigger.set(TRIGGER)
        with patch.object(config.providers.holiday, "market_holiday", side_effect=exc):
            assert api.calculate_theme(date(2026, 1, 5)) == m.THEME_WORK_DAY
        assert [(render(line.text), line.source) for line in api.context().log.lines()] == [
            (f"Market holiday check failed for 2026-01-05, treating it as a work day: {exc}", m.LogSource.SYSTEM)
        ]

    def test_rebuild_logs_holiday_failure(self):
        api.context().log.clear()
        trigger = m.Trigger("theme", log_source=m.LogSource.MANUAL)
        ActiveTrigger.set(trigger)
        with patch.object(config.providers.holiday, "market_holiday", side_effect=ConnectionError("down")):
            api.rebuild_iot_schedule()
        assert {line.source for line in api.context().log.lines()} == {m.LogSource.SYSTEM}

    def test_iot_cron_logs_holiday_failure(self):
        api.context().log.clear()
        with patch.object(config.providers.holiday, "market_holiday", side_effect=ConnectionError("down")):
            inbound.rebuild_iot_cron()
        lines = api.context().log.lines()
        assert lines and all(
            render(line.text).startswith("Market holiday check failed") and line.source is m.LogSource.SYSTEM for line in lines
        )

    def test_override_decides(self):
        api.set_theme_override("day off", date(2026, 1, 5), date(2026, 1, 5))
        assert api.calculate_theme(date(2026, 1, 5)) != m.THEME_WORK_DAY

    def test_weekday_theme_beats_base_theme(self):
        monday = m.Theme("monday", ())
        with patch.object(config, "themes", {**config.themes, "monday": monday}):
            assert api.calculate_theme(date(2026, 1, 5)) == "monday"


# 2026-01-03 is Saturday, 2026-01-04 is Sunday
@pytest.mark.time_machine(datetime(2026, 1, 3, 12, tzinfo=config.settings.tz), tick=False)
class TestGetSchedule:
    @staticmethod
    def _theme(name, *routine_names):
        return m.Theme(name, tuple(m.ThemeEntry(time(8, 0), _routine(n, time(8, 0)), n) for n in routine_names))

    @pytest.fixture(autouse=True)
    def themes(self):
        self.themes = {
            "saturday": self._theme("saturday", "sat-r"),
            "sunday": self._theme("sunday", "sun-r"),
            "work day": self._theme("work day", "work-r"),
            "day off": self._theme("day off", "off-r"),
        }
        with patch.object(config, "themes", self.themes):
            yield

    @staticmethod
    def _names(schedule):
        return [entry.routine.name for _, entry in schedule]

    def test_override_beats_weekday_theme(self):
        self.themes["vacation"] = self._theme("vacation", "vac-r")
        api.set_theme_override("vacation", date(2026, 1, 3), date(2026, 1, 4))
        assert self._names(api.get_schedule()) == ["vac-r", "vac-r"]

    def test_empty_override_clears_weekday_theme(self):
        self.themes["empty"] = self._theme("empty")
        api.set_theme_override("empty", date(2026, 1, 3), date(2026, 1, 4))
        assert self._names(api.get_schedule()) == []

    def test_weekday_theme_used_if_no_override(self):
        assert self._names(api.get_schedule()) == ["sat-r", "sun-r"]

    def test_no_weekday_match_uses_calculate_theme(self):
        del self.themes["saturday"]
        del self.themes["sunday"]
        assert self._names(api.get_schedule()) == ["off-r", "off-r"]

    def test_override_of_removed_theme_ignored(self):
        api.set_theme_override("gone", date(2026, 1, 3), date(2026, 1, 4))
        assert api.current_theme_override() is None
        assert api.calculate_theme(date(2026, 1, 3)) == "saturday"
        assert self._names(api.get_schedule()) == ["sat-r", "sun-r"]

    def test_override_outside_window_ignored(self):
        self.themes["vacation"] = self._theme("vacation", "vac-r")
        api.set_theme_override("vacation", date(2025, 12, 1), date(2025, 12, 31))
        assert self._names(api.get_schedule()) == ["sat-r", "sun-r"]


@pytest.mark.time_machine(datetime(2026, 1, 5, 7, tzinfo=config.settings.tz), tick=False)
def test_delayed_action_twice_reuses_id(ctx, config_ad_hoc):
    action = m.AdhocAction((em.Command(m.Devices(Light.DEN), m.ON),), name="r", reset=False, delay=timedelta(minutes=7))
    with config_ad_hoc({"r": action}):
        api.run_action("r")
        api.run_action("r")
    assert [job.id for job in ctx.scheduler.jobs(m.Queue.ADHOC)] == ["r"]


@pytest.mark.time_machine(datetime(2026, 1, 5, 7, tzinfo=config.settings.tz), tick=False)
def test_routine_listed_twice_gets_two_jobs(ctx, tmp_path):
    ctx.scheduler = Scheduler(str(tmp_path / "jobs.sqlite"), config.settings.tz)
    rule = _routine("r", time(8, 0))
    when = [datetime(2026, 1, 5, hour, tzinfo=config.settings.tz) for hour in (8, 18)]
    with patch.object(api, "get_schedule", return_value=[(at, m.ThemeEntry(at.time(), rule, "r")) for at in when]):
        api.rebuild_iot_schedule()
    assert sorted(job.id for job in ctx.scheduler.jobs(m.Queue.IOT)) == ["iot-r-2026-01-05T08:00", "iot-r-2026-01-05T18:00"]


def _pause(scheduler, queue, name):
    job = next(job for job in scheduler.jobs(queue) if job.name == name)
    scheduler.pause_job(job.id, True, queue)


def _rebuild_ctx(ctx, tmp_path, rules):
    ctx.scheduler = Scheduler(str(tmp_path / "jobs.sqlite"), config.settings.tz)
    manual_coordinator(ctx.scheduler, ctx)
    entries = [
        (datetime(2026, 1, 5, 8 + i, tzinfo=config.settings.tz), m.ThemeEntry(time(8 + i, 0), _routine(n, time(8, 0)), n))
        for i, n in enumerate(rules)
    ]
    return patch.object(api, "get_schedule", return_value=entries)


@pytest.mark.time_machine(datetime(2026, 1, 5, 7, tzinfo=config.settings.tz), tick=False)
def test_two_rebuilds_keep_job_paused(ctx, tmp_path):
    with _rebuild_ctx(ctx, tmp_path, ["a", "b"]):
        api.rebuild_iot_schedule()
        _pause(ctx.scheduler, m.Queue.IOT, "a")
        api.rebuild_iot_schedule()
    assert {job.id: job.disable for job in ctx.scheduler.jobs(m.Queue.IOT)} == {
        "iot-a-2026-01-05T08:00": True,
        "iot-b-2026-01-05T09:00": False,
    }


@pytest.mark.time_machine(datetime(2026, 1, 5, 7, tzinfo=config.settings.tz), tick=False)
def test_boot_sync_drops_removed_routine_job(ctx, tmp_path):
    with _rebuild_ctx(ctx, tmp_path, ["a", "b"]):
        runner.setup_scheduler(ctx)
    with _rebuild_ctx(ctx, tmp_path, ["a"]):
        api.rebuild_iot_schedule()
    assert [job.id for job in ctx.scheduler.jobs(m.Queue.IOT)] == ["iot-a-2026-01-05T08:00"]


@pytest.mark.time_machine(datetime(2026, 1, 5, 7, tzinfo=config.settings.tz), tick=False)
def test_repeated_rebuild_keeps_cron_paused(ctx, tmp_path):
    with _rebuild_ctx(ctx, tmp_path, ["a"]):
        runner.setup_scheduler(ctx)
        _pause(ctx.scheduler, m.Queue.ADHOC, "Iot Cron")
        for _ in range(3):
            api.rebuild_iot_schedule()
    assert {job.name: job.disable for job in ctx.scheduler.jobs(m.Queue.ADHOC)}["Iot Cron"] is True


@pytest.mark.time_machine(datetime(2026, 1, 5, 12, tzinfo=config.settings.tz), tick=False)
class TestPresence:
    ctx = object()

    @staticmethod
    def _presence_routine(name, trigger):
        return _routine(name, time(8, 0), em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=trigger))

    def test_mark_and_query(self):
        assert api.present_names() == set()
        api.mark_present(["Alice"], api.local_now())
        assert api.present_names() == {"Alice"}

    def test_expire(self):
        api.mark_present(["Alice"], api.local_now() - timedelta(minutes=1))
        api.expire_presence(["Alice"])
        assert api.present_names() == set()

    def test_stale_mark_expires(self):
        api.mark_present(["Alice"], datetime(2026, 1, 4, 23, 30, tzinfo=config.settings.tz))
        assert api.present_names() == set()

    def test_iot_job_skips_if_absent(self, command_dispatch):
        rule = self._presence_routine("partner-r", m.Present("Alice"))
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_not_called()

    def test_iot_job_runs_if_present(self, command_dispatch):
        api.mark_present(["Alice"], api.local_now())
        rule = self._presence_routine("partner-r", m.Present("Alice"))
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_called_once_with(
            api.squish((em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=m.Present("Alice")),)), force=False
        )

    def test_iot_job_runs_if_presence_unneeded(self, command_dispatch):
        rule = _routine("r", time(8, 0), em.Command(m.Devices(Light.KITCHEN), m.OFF))
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_called_once_with(api.squish((em.Command(m.Devices(Light.KITCHEN), m.OFF),)), force=False)

    def test_iot_job_system_trigger_bypasses_presence(self, command_dispatch):
        rule = self._presence_routine("reset-r", em.Always())
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_called_once_with(api.squish((em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=em.Always()),)), force=False)

    def test_iot_job_anyone_runs_if_present(self, command_dispatch):
        api.mark_present(["Bob"], api.local_now())
        rule = self._presence_routine("anyone-r", m.Anyone())
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_called_once_with(api.squish((em.Command(m.Devices(Light.KITCHEN), m.OFF, tag=m.Anyone()),)), force=False)

    def test_iot_job_anyone_skips_if_absent(self, command_dispatch):
        rule = self._presence_routine("anyone-r", m.Anyone())
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_not_called()

    @pytest.mark.parametrize(
        ("trigger", "detail"),
        [(m.Weather(m.WeatherCondition.SUNNY), "nobody home"), (m.Present("cora"), "cora absent")],
    )
    def test_skip_log_blames_absence(self, command_dispatch, trigger, detail):
        rule = self._presence_routine("skip-r", trigger)
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_not_called()
        assert _rows() == [("Running `skip-r`", [f"skipped: {detail}"])]

    def test_iot_job_skip_log_lists_weather(self, command_dispatch):
        api.mark_present(["Alice"], api.local_now())
        rule = self._presence_routine("cloudy-r", m.Weather(m.WeatherCondition.CLOUDY))
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_not_called()
        assert any("CLOUDY" in child for _, children in _rows() for child in children)

    def test_iot_job_logs_weather_as_child(self, command_dispatch):
        api.mark_present(["Alice"], api.local_now())
        rule = self._presence_routine("sunny-r", m.Weather(m.WeatherCondition.SUNNY))
        ActiveTrigger.set(m.Trigger("r", log_source=m.LogSource.ROUTINE))
        api.run_schedule_routine(m.IotJob(rule, "r"), ctx=api.context())
        command_dispatch.assert_called_once()
        assert _rows()[0] == ("Running `sunny-r`", ["weather: SUNNY"])
        assert render(api.context().log.last_action) == "Running `sunny-r`"

    def test_same_named_routines_get_two_rows(self, ctx):
        rule = self._presence_routine("sunny-r", m.Weather(m.WeatherCondition.SUNNY))
        at = datetime(2026, 1, 5, 18, tzinfo=config.settings.tz)
        entries = [(at, m.ThemeEntry(at.time(), rule, rid)) for rid in ("r1", "r2")]
        with patch.object(api, "get_schedule", return_value=entries):
            api.rebuild_iot_schedule()
        for job in ctx.scheduler.jobs(m.Queue.IOT):
            job.fn(job.payload, ctx=api.context())
        assert len(_rows()) == 2

    def test_replay_day_skips_absent_people(self, command_dispatch, elapsed_schedule):
        partner = self._presence_routine("partner-r", m.Present("Alice"))
        with elapsed_schedule(partner, "partner-r"):
            api.replay_day(api.local_now())
        command_dispatch.assert_called_once_with((), force=True)

    def test_replay_day_runs_present_people(self, command_dispatch, elapsed_schedule):
        api.mark_present(["Alice"], api.local_now())
        partner = self._presence_routine("partner-r", m.Present("Alice"))
        with elapsed_schedule(partner, "partner-r"):
            api.replay_day(api.local_now())
        squished = command_dispatch.call_args.args[0]
        assert [(c.subject.one(), c.value) for c in squished] == [(Light.KITCHEN, m.OFF)]

    def test_replay_day_skips_skip_replay(self, command_dispatch, elapsed_schedule):
        api.mark_present(["Alice"], api.local_now())
        meeting = replace(self._presence_routine("meeting-r", m.Present("Alice")), tags=frozenset({m.SKIP_REPLAY_TAG}))
        with elapsed_schedule(meeting, "meeting-r"):
            api.replay_day(api.local_now())
        command_dispatch.assert_called_once_with((), force=True)

    def test_check_presence_survives_unresolved_host(self, fake_lan):
        def resolve(host):
            if host == "alice.local":
                raise RuntimeError("dns boom")
            return "10.0.0.2"

        with (
            patch.object(
                config,
                "people",
                (
                    m.Person("Alice", (m.Host("alice.local", "aa:aa:aa:aa:aa:aa"),)),
                    m.Person("Bob", (m.Host("bob.local", "bb:bb:bb:bb:bb:bb"),)),
                ),
            ),
            patch.object(net.socket, "gethostbyname", side_effect=resolve),
        ):
            api.check_presence()
        assert api.present_names() == {"Bob"}

    def test_check_presence_tags_only_reads_memory(self):
        with (
            patch.object(config, "people", ()),
            patch.object(net.presence, "tagged", frozenset({"Alice"})),
        ):
            api.mark_present(["Alice"], api.local_now())
            assert api.check_presence() == {"Alice"}

    def test_pause_hides_evidence_until_resume(self):
        api.mark_present(["Alice"], api.local_now() - timedelta(minutes=1))
        api.pause_presence()
        assert api.present_names() == set()
        api.resume_presence()
        assert api.present_names() == {"Alice"}

    def test_marks_during_pause_count(self):
        api.pause_presence()
        api.mark_present(["Alice"], api.local_now() + timedelta(seconds=1))
        assert api.present_names() == {"Alice"}

    def test_future_checkin_survives_pause_and_expiry(self):
        api.mark_present(["Alice"], api.local_now() + timedelta(hours=1))
        api.pause_presence()
        api.expire_presence(["Alice"])
        assert api.present_names() == {"Alice"}

    def test_force_expire_drops_future_checkin(self):
        api.mark_present(["Alice"], api.local_now() + timedelta(hours=1))
        api.expire_presence(["Alice"], force=True)
        assert api.present_names() == set()

    @staticmethod
    def _texts():
        return [render(line.text) for line in api.context().log.lines()]

    def test_mark_reports_detected_once(self):
        api.mark_present(["Alice"], api.local_now())
        before = self._texts()
        assert any("Presence detected: `Alice`" in text for text in before)
        api.mark_present(["Alice"], api.local_now())
        assert self._texts() == before

    def test_report_waits_for_resume(self):
        api.pause_presence()
        entries = len(self._texts())
        api.mark_present(["Alice"], api.local_now() + timedelta(seconds=1))
        assert len(self._texts()) == entries
        api.resume_presence()
        assert any("Presence detected: `Alice`" in text for text in self._texts())

    def test_report_logs_lost_after_expiry(self):
        api.mark_present(["Alice"], api.local_now())
        api.expire_presence(["Alice"], force=True)
        assert render(api.context().log.lines()[0].text) == "Presence lost: `Alice`"

    def test_check_probes_stale_tags_or_all_if_asked(self):
        api.mark_present(["Bob"], api.local_now())
        api.mark_present(["Alice"], api.local_now() - timedelta(hours=10))
        with (
            patch.object(net.presence, "tagged", frozenset({"Alice", "Bob", "Carol"})),
            patch.object(net.presence, "probe") as probe,
            patch.object(net, "scan_presence", return_value=(set(), [])),
        ):
            api.check_presence()
            probe.assert_called_once_with({"Alice"})
            probe.reset_mock()
            api.check_presence(probe=True)
        probe.assert_called_once_with({"Alice", "Carol"})


@pytest.mark.parametrize(
    "cfg, expected",
    [
        (
            [
                _cmd(Light.KITCHEN, 10),
                _cmd(Light.KITCHEN, m.ON),
                _cmd(Light.KITCHEN, 20),
                _cmd(Light.KITCHEN, m.ON),
                _cmd(Light.KITCHEN, m.OFF),
            ],
            (_cmd(Light.KITCHEN, 20), _cmd(Light.KITCHEN, m.OFF)),
        ),
        ([_cmd(Light.KITCHEN, m.ON), _cmd(Light.KITCHEN, m.OFF)], (_cmd(Light.KITCHEN, m.OFF),)),
        ([_cmd(Light.KITCHEN, 20), _cmd(Light.KITCHEN, m.ON)], (_cmd(Light.KITCHEN, 20), _cmd(Light.KITCHEN, m.ON))),
        ([_cmd(Light.KITCHEN, m.OFF), _cmd(Light.KITCHEN, m.ON)], (_cmd(Light.KITCHEN, m.ON),)),
    ],
    ids=["dim_then_off", "just_off", "dim_on", "just_on"],
)
def test_squish_one_dev(cfg, expected):
    assert api._squish(cfg) == expected


@pytest.mark.parametrize(
    "commands, expected",
    [
        (
            (_cmd(Light, m.OFF), _cmd(Light.KITCHEN, m.ON)),
            (_cmd(Light.KITCHEN, m.ON), _cmd(Light.DEN, m.OFF), _cmd(Light.LAMP, m.OFF), _cmd(Light.STUDY, m.OFF)),
        ),
        (
            (_cmd(Light, m.ON), _cmd(Light.KITCHEN, m.ON)),
            (_cmd(Light.KITCHEN, m.ON), _cmd(Light.DEN, m.ON), _cmd(Light.LAMP, m.ON), _cmd(Light.STUDY, m.ON)),
        ),
        (
            (_cmd(Light, m.OFF), _cmd(Light.KITCHEN, 10), _cmd(Light, m.OFF)),
            (
                _cmd(Light.KITCHEN, 10),
                _cmd(Light.KITCHEN, m.OFF),
                _cmd(Light.DEN, m.OFF),
                _cmd(Light.LAMP, m.OFF),
                _cmd(Light.STUDY, m.OFF),
            ),
        ),
    ],
    ids=["everything_off_start", "double_on", "dim_then_off"],
)
def test_squish_expands(commands, expected):
    assert api.squish(commands) == expected


def test_squish_stop_then_volume():
    commands = (_cmd(Chromecast, "stop"), _cmd(Chromecast, "stop"), _cmd(Chromecast.KITCHEN, 10))
    assert api.squish(commands) == (_cmd(Chromecast.KITCHEN, "stop"), _cmd(Chromecast.KITCHEN, 10))


def test_op_cmp_dim():
    assert api._op_cmp(_cmd(Light.KITCHEN, 50)) == (0, -1)


def test_op_cmp_on():
    assert api._op_cmp(_cmd(Light.KITCHEN, m.ON)) == (0, 0)


def test_op_cmp_off():
    assert api._op_cmp(_cmd(Light.KITCHEN, m.OFF)) == (0, 1)


def test_op_cmp_sorts_dim_on_off():
    commands = [_cmd(Light.KITCHEN, m.OFF), _cmd(Light.DEN, m.ON), _cmd(Light.LAMP, 50)]
    assert sorted(commands, key=api._op_cmp) == [_cmd(Light.LAMP, 50), _cmd(Light.DEN, m.ON), _cmd(Light.KITCHEN, m.OFF)]


def test_op_cmp_sorts_by_type():
    commands = [_cmd(Chromecast.KITCHEN, m.ON), _cmd(Light.KITCHEN, m.ON)]
    assert sorted(commands, key=api._op_cmp) == [_cmd(Light.KITCHEN, m.ON), _cmd(Chromecast.KITCHEN, m.ON)]


def _routine(name, when, *commands, skip_replay=False):
    steps = tuple(em.Step(c.tag or em.And(), c) for c in commands)
    tags = frozenset({m.SKIP_REPLAY_TAG}) if skip_replay else frozenset()
    return em.Rule(steps, name=name, tags=tags)


def _ac(**attributes):
    return patch.object(broker, "snapshot", return_value=[m.DeviceState(m.Device("clip-1", "unit", "lg_ac"), attributes, None)])


def test_runtime_ignores_unsaid_field_change():
    subject = em.Subject()
    values = {subject: m.AcState(m.ON, "cool", "low", 72)}
    runtime = api.runtime()
    runtime.evaluate([em.Rule((em.Step(em.Has(subject), em.Command(subject, "x")),))], read=values.__getitem__, force=True)
    values[subject] = m.AcState(m.ON, "cool")
    assert runtime.world(values.__getitem__).changed(subject) is None
    values[subject] = m.AcState(m.ON, "heat")
    assert runtime.world(values.__getitem__).changed(subject) == (m.AcState(m.ON, "cool", "low", 72), m.AcState(m.ON, "heat"))


def test_squish_logs_unsaid_field_conflict():
    commands = (
        em.Command(m.Devices(Light.KITCHEN), m.LightState(switch=m.ON)),
        em.Command(m.Devices(Light.KITCHEN), m.LightState(switch=m.ON, level=50)),
    )
    squished = api.squish(commands, log_conflicts=True)
    assert [c.value for c in squished] == [m.LightState(switch=m.ON, level=50)]
    assert [line.text for line in api.context().log.lines()] == [
        m.Text(api.Message.CONFLICTING_ARMS, device=Light.KITCHEN.name, states="on, 50")
    ]


def test_squish_conflict_worker_thread_unset():
    commands = (
        em.Command(m.Devices(Light.KITCHEN), m.LightState(switch=m.OFF)),
        em.Command(m.Devices(Light.KITCHEN), m.LightState(switch=m.ON)),
    )
    worker = threading.Thread(target=api.squish, args=(commands,), kwargs={"log_conflicts": True})
    worker.start()
    worker.join()
    [line] = api.context().log.lines()
    assert (line.thread, line.source) == (None, m.LogSource.SYSTEM)


class TestCancelledListener:
    def test_cancel_ad_hoc_job_logs(self, ctx, config_ad_hoc):
        job = SimpleNamespace(id="movie", name="Nice Name")
        with config_ad_hoc({"movie": object()}):
            inbound.on_cancelled(queue=None, job=job, ctx=ctx)
        [line] = ctx.log.lines()
        assert (render(line.text), line.source) == ("Cancelled: `Nice Name`", m.LogSource.MANUAL)

    def test_cancel_other_job_logs_nothing(self, ctx, config_ad_hoc):
        with config_ad_hoc({}):
            inbound.on_cancelled(queue=None, job=SimpleNamespace(id="other", name="Other"), ctx=ctx)
        assert ctx.log.lines() == []

    def test_scheduler_fires_cancel_listener(self, ctx, tmp_path):
        ctx.scheduler = Scheduler(str(tmp_path / "jobs.sqlite"), config.settings.tz)
        seen = []
        ctx.scheduler.add_listener(oq.Event.CANCELED, lambda *, queue, job, ctx: seen.append(job.id))
        ctx.scheduler.once(inbound.refresh_stats_cron, datetime(2030, 1, 1, tzinfo=config.settings.tz), id="movie", name="Nice Name")
        ctx.scheduler.start(ctx)
        assert ctx.scheduler.cancel("movie", m.Queue.ADHOC)
        assert seen == ["movie"]


@pytest.fixture
def media_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "settings", config.settings._replace(media_dir=str(tmp_path)))
    return tmp_path


def _writer(calls):
    def make(path):
        calls.append(path)
        path.write_bytes(b"x")
        return "Song"

    return make


def test_media_miss_builds(media_dir):
    file = api._media(m.MediaKind.YOUTUBE, "a.m4a", _writer([]))
    assert (file.kind, file.title) == (m.MediaKind.YOUTUBE, "Song")
    assert (media_dir / "a.m4a").read_bytes() == b"x"
    assert sqlite.fetch_media_file("a.m4a") == file


def test_media_hit_skips_make(media_dir):
    calls = []
    api._media(m.MediaKind.YOUTUBE, "a.m4a", _writer(calls))
    api._media(m.MediaKind.YOUTUBE, "a.m4a", _writer(calls))
    assert calls == [media_dir / "a.m4a"]


def test_media_missing_file_rebuilds(media_dir):
    calls = []
    api._media(m.MediaKind.ALERT, "a.mp4", _writer(calls))
    (media_dir / "a.mp4").unlink()
    api._media(m.MediaKind.ALERT, "a.mp4", _writer(calls))
    assert len(calls) == 2


def test_sync_media_drops_orphans(media_dir):
    api._media(m.MediaKind.YOUTUBE, "keep.m4a", _writer([]))
    api._media(m.MediaKind.YOUTUBE, "gone.m4a", _writer([]))
    (media_dir / "gone.m4a").unlink()
    (media_dir / "orphan.m4a").write_bytes(b"x")
    api.sync_media()
    assert sorted(p.name for p in media_dir.iterdir()) == ["keep.m4a"]
    assert sqlite.fetch_media_names() == {"keep.m4a"}


def test_alert_emergency_video_cached(media_dir):
    name = f"alert-{hashlib.sha256(b'Leak').hexdigest()[:16]}.mp4"
    with (
        patch.object(alerts, "render_alert_video", return_value=b"v") as render,
        patch.object(config.providers.chromecast, "play") as play,
    ):
        api.alert(m.Alarm.EMERGENCY, text=m.Text.literal("Leak"))
        api.alert(m.Alarm.EMERGENCY, text=m.Text.literal("Leak"))
    render.assert_called_once_with("Leak")
    videos = [c.args[1] for c in play.call_args_list if isinstance(c.args[1], m.AlertVideo)]
    assert videos and set(videos) == {m.AlertVideo(f"http://orc.test/media/{name}")}
