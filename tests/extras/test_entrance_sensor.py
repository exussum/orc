from datetime import UTC, datetime, time, timedelta
from unittest.mock import MagicMock, call
from uuid import uuid4

import pytest
from orc_engine import model as em
from orc_extras import entrance_sensor, react
from orc_extras.entrance_sensor import Settings, plugins

import orc
from orc import api
from orc import model as m
from orc.dal.mqtt import hubitat
from orc.interfaces.web import group_log
from orc.log import ActiveThread, ActiveTrigger, Log
from tests.harness import NOW, Chromecast, Light, Sensor, plugin_config, queued, render, texts

EVENT = m.Broker("5", origin="hubitat", log_source=m.LogSource.EXTERNAL)

_NIGHTTIME = datetime(2024, 1, 1, 3, tzinfo=UTC)
_FUTURE = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture
def ctx(ctx, frozen_clock):
    ctx.engine = api.runtime()  # built after frozen_clock sets the UTC timezone
    ctx.api.reader.return_value = _no_world
    ctx.api.present_names.return_value = set()
    ctx.config.registry = orc.config.registry
    ctx.config.people = (m.Person("Rex", ()),)
    ctx.config.tags = []
    ctx.config.plugin_configs = plugin_config(entrance_sensor, "entrance_sensor")
    ctx.plugin_state = {entrance_sensor: None}
    ctx.config.ad_hoc_routines = {
        "AD_HOC_LIGHTS_OFF": m.AdhocAction((_cmd(Light.KITCHEN, m.OFF), _cmd(Light.STUDY, m.OFF)), name="Lights Off", reset=False),
        "AD_HOC_LAMP_OFF": m.AdhocAction((_cmd(Light.LAMP, m.OFF),), name="Lamp Off", reset=False),
        "AD_HOC_SILENCE": m.AdhocAction((_cmd(Chromecast.KITCHEN, m.STOP),), name="Silence", reset=False),
        "AD_HOC_DOG": m.AdhocAction((_cmd(Chromecast.KITCHEN, m.RESUME),), name="Dog", reset=False),
        "AD_HOC_DAY_SCENE": m.AdhocAction((_cmd(Light.KITCHEN, 20),), name="Day Scene", reset=False),
        "AD_HOC_NIGHT_SCENE": m.AdhocAction((_cmd(Light.STUDY, 1), _cmd(Chromecast.KITCHEN, m.STOP)), name="Night Scene", reset=False),
    }
    return ctx


@pytest.fixture
def sensor(ctx):
    entrance_sensor.setup(ctx)
    return ctx.api.add_listener.call_args.args[0].args[1]


@pytest.fixture
def nobody_home_ctx(ctx):
    ctx.api.check_presence.return_value = set()
    return ctx


def test_day_walk_in_brightens_entrance(ctx, sensor):
    _trigger_sensor(ctx, sensor, "5", "active")
    ctx.api.dispatch.assert_called_once_with((em.Command(m.Devices(Light.KITCHEN), 20),), force=True)


def test_night_walk_in_dims_and_stops_media(ctx, sensor):
    ctx.frozen.move_to(_NIGHTTIME)
    _trigger_sensor(ctx, sensor, "5", "active")
    ctx.api.dispatch.assert_called_once_with(
        (em.Command(m.Devices(Light.STUDY), 1), em.Command(m.Devices(Chromecast.KITCHEN), m.STOP)),
        force=True,
    )


def test_walk_in_uses_first_matching_window(ctx, sensor, frozen_clock):
    sensor.timed = (_window("Afternoon", time(14), time(16), _cmd(Light.STUDY, 50)), *sensor.timed)
    _trigger_sensor(ctx, sensor, "5", "active")
    executed = ctx.api.dispatch.call_args[0][0]
    assert em.Command(m.Devices(Light.STUDY), 50) in executed
    assert em.Command(m.Devices(Light.KITCHEN), 20) not in executed


def test_walk_in_outside_windows_does_nothing(ctx, sensor):
    sensor.timed = (_window("Morning", time(8), time(9), _cmd(Light.KITCHEN, 20)),)
    _trigger_sensor(ctx, sensor, "5", "active")
    ctx.api.dispatch.assert_called_once_with((), force=True)


def test_walk_in_after_shutdown_restores_lights(ctx, sensor):
    snap = _snapshot(
        em.Command(m.Devices(Light.LAMP), m.ON),  # how the house looked before shutdown
        em.Command(m.Devices(Light.KITCHEN), m.OFF),  # entrance lights: off because the plugin turned them off
        em.Command(m.Devices(Light.STUDY), m.OFF),
    )
    ctx.engine.save_snapshot(plugins.SNAPSHOT_NAME, snap)
    _trigger_sensor(ctx, sensor, "5", "active")
    executed = ctx.api.dispatch.call_args[0][0]
    assert {c.subject.one(): c.value for c in executed} == {
        Light.LAMP: m.ON,  # restored
        Light.KITCHEN: 20,  # follows the current window, never the snapshot
    }


@pytest.mark.parametrize("event", ["active", "inactive"])
def test_motion_pushes_cleanup_job(ctx, sensor, event):
    _trigger_sensor(ctx, sensor, "5", event)
    jobs = [(job.fn.fn, job.run_at, job.id) for job in queued(ctx)]
    assert jobs == [(plugins._run_trigger_sensor_off, NOW + timedelta(minutes=2), "trigger-sensor")]


def test_before_set_captured_once(ctx, sensor):
    ctx.api.present_names.return_value = {"Rex"}
    ctx.plugin_state = {entrance_sensor: None}
    _trigger_sensor(ctx, sensor, "5", "active")
    ctx.api.present_names.return_value = set()
    _trigger_sensor(ctx, sensor, "5", "inactive")
    _trigger_sensor(ctx, sensor, "5", "active")
    assert ctx.plugin_state[entrance_sensor].present_before == {"Rex"}


def test_motion_groups_under_trigger_entry(ctx, sensor):
    ctx.plugin_state = {entrance_sensor: None}
    _trigger_sensor(ctx, sensor, "5", "active", EVENT)
    assert texts(ctx) == [plugins.TRIGGER_MSG, "Applying `Day` rules"]
    threads = [line.thread for line in reversed(ctx.log.lines())]
    assert threads[0] is not None and threads[0] == threads[1]


def test_arrival_react_line_joins_visit(ctx):
    # Entrance's listener is registered before react's, as in the scenario config
    ctx.log = Log(lambda: NOW, MagicMock())
    ctx.config.plugin_configs = {**plugin_config(entrance_sensor, "entrance_sensor"), **plugin_config(react, "react_arrival")}
    ctx.plugin_state = {entrance_sensor: None}
    entrance_sensor.setup(ctx)
    react.setup(ctx)
    listeners = [c.args[0] for c in ctx.api.add_listener.call_args_list]
    status = m.Status(m.Device("5", "HALL", "hubitat"), "motion", "inactive", "active", hubitat.HubitatSource.HUBITAT)

    ActiveThread.clear()  # the broker clears the thread before each status
    ActiveTrigger.set(m.Broker("5", origin="hubitat", log_source=m.LogSource.EXTERNAL))
    for listener in listeners:
        listener(status)
    for job in queued(ctx):
        job.fn(job.payload, ctx=ctx)  # the job carries its trigger and thread

    lines = ctx.log.lines()
    assert lines[0].thread is not None
    assert {line.thread for line in lines} == {lines[0].thread}
    [visit] = group_log(lines)
    assert render(visit.head.text) == plugins.TRIGGER_MSG
    assert "Running `Arrival lamp`" in [render(child.text) for child in visit.children]


def test_entrance_lights_turn_off_behind_you(ctx, sensor):
    _trigger_sensor(ctx, sensor, "5", "inactive")
    ctx.api.run_action.assert_called_once_with("AD_HOC_LIGHTS_OFF")


def test_someone_home_stops_media(sensor, nobody_home_ctx):
    nobody_home_ctx.api.check_presence.return_value = {"alice"}
    _cleanup(sensor, nobody_home_ctx)
    nobody_home_ctx.api.run_action.assert_called_once_with("AD_HOC_SILENCE")
    assert _lines(nobody_home_ctx) == [sensor.message.log_present]


def test_listener_alone_keeps_media_playing(sensor, nobody_home_ctx):
    nobody_home_ctx.api.check_presence.return_value = {"Rex"}
    _cleanup(sensor, nobody_home_ctx)
    nobody_home_ctx.api.run_action.assert_called_once_with("AD_HOC_DOG")
    assert _lines(nobody_home_ctx) == [sensor.message.log_absent]


def test_listener_alone_restores_pre_visit_state(sensor, nobody_home_ctx):
    # An undetected visitor left: put the lights back how the dog had them
    nobody_home_ctx.api.check_presence.return_value = {"Rex"}
    _cleanup(sensor, nobody_home_ctx)
    nobody_home_ctx.api.restore_scene.assert_called_once_with(plugins.SNAPSHOT_NAME, ())


def test_people_home_beat_listener(sensor, nobody_home_ctx):
    nobody_home_ctx.api.check_presence.return_value = {"alice", "Rex"}
    _cleanup(sensor, nobody_home_ctx)
    assert _lines(nobody_home_ctx) == [sensor.message.log_present]


def test_empty_house_shuts_down_snaps_and_pushes(sensor, nobody_home_ctx):
    _cleanup(sensor, nobody_home_ctx)
    nobody_home_ctx.api.override_scene.assert_called_once_with(
        plugins.SNAPSHOT_NAME,
        (em.Command(m.Devices(Light.LAMP), m.OFF),),
        NOW + timedelta(minutes=45),
        plugins.SNAPSHOT_NAME,
    )
    nobody_home_ctx.api.run_action.assert_not_called()
    assert texts(nobody_home_ctx) == [sensor.message.log_shutdown, sensor.message.log_nobody]


def test_shutdown_after_person_left_unpushed(sensor, nobody_home_ctx):
    _cleanup(sensor, nobody_home_ctx, present_before={"Rex"})
    assert texts(nobody_home_ctx) == [sensor.message.log_shutdown]


@pytest.mark.parametrize(
    "contact, expected",
    [
        ("open", "log_door_open"),
        ("closed", "log_shutdown"),
        (None, "log_shutdown"),
    ],
)
def test_door_state_drives_cleanup(sensor, nobody_home_ctx, contact, expected):
    _seed_devices(nobody_home_ctx, *([_door(contact)] if contact else []))
    _cleanup(sensor, nobody_home_ctx)
    assert _lines(nobody_home_ctx) == [getattr(sensor.message, expected)]


def test_setup_compiles_windows(sensor):
    assert sensor.timed == (
        _window("Day", time(8), time(22), _cmd(Light.KITCHEN, 20)),
        _window("Night", time(22), time(8), _cmd(Light.STUDY, 1), _cmd(Chromecast.KITCHEN, m.STOP)),
    )


def test_cleanup_checks_presence_then_resumes(sensor, nobody_home_ctx):
    _cleanup(sensor, nobody_home_ctx)
    expected = [
        call.check_presence(probe=True),
        call.resume_presence(),
    ]
    calls = [c for c in nobody_home_ctx.api.mock_calls if c in expected]
    assert calls == expected


def test_walk_in_pauses_and_purges_presence(ctx, sensor):
    ctx.plugin_state = {entrance_sensor: None}
    _trigger_sensor(ctx, sensor, "5", "active")
    ctx.api.pause_presence.assert_called_once_with()
    ctx.api.delete_all_presence.assert_called_once_with()


def test_walk_out_leaves_presence_alone(ctx, sensor):
    _trigger_sensor(ctx, sensor, "5", "inactive")
    ctx.api.pause_presence.assert_not_called()
    ctx.api.delete_all_presence.assert_not_called()


def test_other_devs_ignored(ctx, sensor):
    _trigger_sensor(ctx, sensor, "99", "active")
    ctx.api.dispatch.assert_not_called()


def test_unknown_events_ignored(ctx, sensor):
    _trigger_sensor(ctx, sensor, "5", "other")
    ctx.api.dispatch.assert_not_called()
    assert queued(ctx) == []


def _cmd(device, state):
    return em.Command[str, m.Devices](m.Devices(device), state)


def _window(name, start, stop, *commands):
    return em.Rule(tuple(em.Step(em.During(start, stop), c) for c in commands), name=name)


def _snapshot(*commands, end=_FUTURE):
    return m.SnapShot(routine=tuple(commands), end=end)


def _no_world(subject):
    raise KeyError(subject)


def _lines(ctx):
    return [render(line.text) for line in reversed(ctx.log.lines()) if not line.notified]


def _cleanup(sensor, nobody_home_ctx, present_before=()):
    thread = uuid4()
    nobody_home_ctx.plugin_state = {entrance_sensor: plugins.Visit(thread, set(present_before))}
    ActiveTrigger.set(m.Trigger("test", log_source=plugins.Log.ENTRANCE))
    ActiveThread.set(thread)
    plugins._run_trigger_sensor_off(sensor, ctx=nobody_home_ctx)


def _trigger_sensor(ctx, sensor, device_id, event, trigger=None):
    old = "inactive" if event == "active" else "active"
    name = "HALL" if device_id == "5" else f"device {device_id}"
    ActiveTrigger.set(trigger or m.Broker(device_id, origin="hubitat", log_source=m.LogSource.EXTERNAL))
    plugins._on_event(
        ctx,
        sensor,
        m.Status(m.Device(device_id, name, "hubitat"), "motion", old, event, hubitat.HubitatSource.HUBITAT),
    )
    for job in queued(ctx, plugins._run_motion):
        ctx.scheduler.cancel(job.id, m.Queue.ADHOC)
        plugins._run_motion(job.payload, ctx=ctx)


def _seed_devices(nobody_home_ctx, *devices):
    nobody_home_ctx.api.device_states.return_value = list(devices)


def _door(state):
    return m.DeviceState(m.Device("5", "HALL", "hubitat"), {"contact": state, "battery": "98"}, None)


def test_entrance_cfg_loads(sensor):
    assert sensor.setting == Settings(
        cleanup_delay_minutes=2,
        entrance=Sensor.HALL,
        patio_door=Sensor.HALL,
        active_event="active",
        inactive_event="inactive",
        snapshot=45,
        listener="Rex",
    )
    assert sensor.message.log_shutdown == "Trigger sensor off: applying OFF"
    assert sensor.rules.shutdown == "AD_HOC_LAMP_OFF"
    assert sensor.rules.absent == "AD_HOC_DOG"


def test_entrance_ble_needs_slower_cleanup(ctx):
    config = ctx.config.plugin_configs[entrance_sensor.CONFIG]
    ctx.config.plugin_configs[entrance_sensor.CONFIG] = config.replace("cleanup_delay_minutes  2", "cleanup_delay_minutes  0")
    ctx.config.tags = [m.BleTag("Rex", "Rex Tag")]
    with pytest.raises(ValueError, match="cleanup_delay_minutes"):
        entrance_sensor.setup(ctx)
