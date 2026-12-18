from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest
from command_cfg import ConfigError
from flask import Flask
from orc_engine import engine
from orc_engine import model as em
from orc_extras import react
from orc_extras.react import model, plugins, web
from orc_queue import api as queue_api

import orc
from orc import api
from orc import model as m
from orc.dal.mqtt import hubitat
from orc.log import ActiveTrigger
from orc.model import DeviceEnum

from .conftest import NOW, plugin_config, queued, texts

TRIGGER = m.Trigger("react", log_source=model.Log.REACT)
EVENT = m.Broker("3", origin="hubitat", log_source=m.LogSource.EXTERNAL)
_PAUSE_ERRORS = [
    ("react_pause_zero", ConfigError, "Invalid --pause 0"),
    ("react_pause_mismatch", ValueError, "same --pause"),
]


class Light(DeviceEnum):
    KITCHEN = ("1", frozenset([m.Capability.change_level]))
    DEN = ("2", frozenset())
    LAMP = ("3", frozenset())
    STUDY = ("4", frozenset([m.Capability.change_level, m.Capability.color]))


class AC(DeviceEnum):
    BEDROOM = "clip-1"


class Chromecast(DeviceEnum):
    KITCHEN = "kitchen-cast"


class Sensor(DeviceEnum):
    HALL = "5"


DEVICE_ENUMS = {"Light": Light, "AC": AC, "Chromecast": Chromecast, "Sensor": Sensor}


@pytest.fixture
def ctx(ctx, frozen_clock):
    ctx.engine = engine.Runtime(UTC)
    ctx.api.reader.return_value = _world_read(ctx)
    ctx.api.squish.side_effect = lambda commands, **kwargs: api.squish(commands, **kwargs)
    ctx.api.capture_acs.return_value = (m.AcStatus(AC.BEDROOM, m.AcState(power=m.OFF)),)
    ctx.config.registry = orc.config.registry
    ctx.api.dewpoint.side_effect = api.dewpoint
    ctx.plugin_state = {react: model.State((), {}, {})}
    return ctx


@pytest.fixture
def react_rules(ctx):
    ctx.config.plugin_configs = plugin_config(react, "react")
    rules = react.setup(ctx)
    ctx.sources = ctx.api.add_listener.call_args.args[0].args[1]
    return rules


def _edge(status):
    return m.Broker(status.device.id, origin=status.device.source, log_source=m.LogSource.EXTERNAL)


def deliver(ctx, status, trigger=None):
    ActiveTrigger.set(trigger or _edge(status))
    plugins._on_event(ctx, ctx.sources, status)
    for job in [job for job in ctx.scheduler.jobs(m.Queue.ADHOC) if job.name == "React"]:
        ctx.scheduler.cancel(job.id, m.Queue.ADHOC)
        job.context = ctx
        queue_api.run(job)


@pytest.fixture
def ruleset(ctx):
    def ruleset(watches, sources):
        ctx.plugin_state[react].watches = tuple(watches)
        ctx.plugin_state[react].name_of = {w: w.rule.name for w in watches}
        ctx.sources = sources

    return ruleset


@pytest.fixture
def device_report(ctx):
    def device_report(device_id, attributes, old=None, trigger=None):
        name = next((e.name for cls in DEVICE_ENUMS.values() for e in cls if e.value == device_id), device_id)
        state = m.DeviceState(m.Device(device_id, name, "hubitat"), attributes, None)
        known = ctx.api.device_states.return_value
        others = [s for s in known if s.device.id != device_id] if isinstance(known, list) else []
        ctx.api.device_states.return_value = [*others, state]
        attribute = next(iter(attributes))
        deliver(ctx, m.Status(state.device, attribute, old, attributes[attribute], hubitat.HubitatSource.HUBITAT), trigger)

    return device_report


@pytest.fixture
def pending_jobs(ctx, react_rules, device_report):
    device_report("3", {"switch": m.ON}, m.OFF)  # rule 0 has --delay, so it goes pending
    [job] = queued(ctx)
    return job.id


def test_event_queued_not_run_on_mqtt_thread(ctx, react_rules):
    status = m.Status(m.Device("3", "LAMP", "hubitat"), "switch", m.OFF, m.ON, hubitat.HubitatSource.HUBITAT)
    ActiveTrigger.set(EVENT)
    plugins._on_event(ctx, ctx.sources, status)
    ctx.api.dispatch.assert_not_called()
    [job] = queued(ctx, plugins._run_event)
    assert (job.payload, job.name) == ((ctx.sources, status), "React")


def test_unwatched_dev_event_queues_nothing(ctx, react_rules):
    ActiveTrigger.set(EVENT)
    plugins._on_event(ctx, ctx.sources, m.Status(m.Device("999", "other", "hubitat"), "switch", m.OFF, m.ON, hubitat.HubitatSource.HUBITAT))
    assert queued(ctx) == []


@pytest.fixture
def ac_report(ctx):
    def ac_report(state):
        ctx.api.capture_acs.return_value = (m.AcStatus(AC.BEDROOM, state),)

    return ac_report


@pytest.fixture
def dispatches(ctx):
    return lambda: [(e.subject.one(), e.value) for c in ctx.api.dispatch.call_args_list for e in c.args[0]]


def _queued_react(ctx):
    return [job for job in ctx.scheduler.jobs(m.Queue.ADHOC) if job.fn.fn is plugins._run_react]


@pytest.fixture
def deferred_run(ctx):
    def deferred_run():
        [job] = _queued_react(ctx)
        plugins._run_react(job.payload, ctx=ctx)

    return deferred_run


def test_cfg_compiles_rules(ctx, react_rules):
    rules = react_rules
    assert len(rules) == 8
    assert rules[0].condition == model.Transition(model.MqttDeviceSubject(Light.LAMP, "switch"), m.ON)
    assert rules[1].condition == model.Transition(model.MqttDeviceSubject(Light.DEN, "switch"), m.ON)
    assert rules[0].rule.steps[0].command == em.Command(m.Devices(Light.LAMP), m.OFF)
    assert rules[0].delay == timedelta(minutes=10)
    assert ctx.api.add_listener.call_args.args[0].args[1] == {"3": Light.LAMP, "2": Light.DEN, "5": Sensor.HALL}


def test_cooldown_option_overrides_default(react_rules):
    assert react_rules[0].cooldown == model.COOLDOWN
    assert react_rules[2].cooldown == timedelta(seconds=60)


def test_switch_on_scheds_reaction(ctx, react_rules, device_report):
    device_report("3", {"switch": m.ON}, m.OFF, EVENT)
    [job] = queued(ctx, plugins._run_react)
    assert job.id.startswith("react-")
    assert isinstance(job.payload, em.Defer)


def test_first_report_after_boot_not_transition(ctx, ruleset, device_report):
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF), {"3": Light.LAMP, "2": Light.DEN})
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("3", "LAMP", "hubitat"), {"switch": m.ON}, None)]
    device_report("2", {"level": 50}, 20)
    ctx.api.dispatch.assert_not_called()
    device_report("3", {"switch": m.ON}, m.OFF)
    ctx.api.dispatch.assert_called_once()


def test_switch_already_on_scheds_nothing(ctx, react_rules, device_report):
    device_report("3", {"switch": m.ON}, m.ON)
    assert ctx.scheduler.jobs(m.Queue.ADHOC) == []


def test_switch_off_cancels_pending_jobs(ctx, pending_jobs, device_report):
    device_report("3", {"switch": m.OFF}, m.ON)  # reverse edge cancels the pending
    assert pending_jobs not in {job.id for job in queued(ctx)}


def test_sleeping_rule_scheds_only_recheck(ctx, react_rules, device_report):
    ActiveTrigger.set(TRIGGER)
    plugins.sleep(ctx, "Lights off")
    device_report("3", {"switch": m.ON}, m.OFF)
    assert {job.fn.fn for job in queued(ctx)} == {plugins._recheck}


def test_sleep_cancels_pending_job(ctx, pending_jobs):
    ActiveTrigger.set(TRIGGER)
    plugins.sleep(ctx, "Lights off")
    assert pending_jobs not in {job.id for job in queued(ctx)}


def test_run_react_dispatches_action(ctx, ruleset, dispatches, deferred_run, device_report):
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, delay=10), {"3": Light.LAMP})
    device_report("3", {"switch": m.ON}, m.OFF)
    [job] = _queued_react(ctx)
    ctx.frozen.move_to(job.run_at)
    deferred_run()
    assert dispatches() == [(Light.LAMP, m.OFF)]


def test_queued_run_react_job_dispatches(ctx, ruleset, dispatches, device_report):
    # Regression: the queue passes only `ctx` and `payload` by name, so _run_react must name its payload `payload`.
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, delay=10), {"3": Light.LAMP})
    device_report("3", {"switch": m.ON}, m.OFF)
    [job] = _queued_react(ctx)
    ctx.frozen.move_to(job.run_at)
    job.context = ctx
    queue_api.run(job)
    assert dispatches() == [(Light.LAMP, m.OFF)]


def test_consecutive_fires_log_same_trigger(ctx, ruleset, device_report):
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF), {"3": Light.LAMP})
    device_report("3", {"switch": m.ON}, m.OFF, EVENT)
    ctx.frozen.move_to(NOW + timedelta(seconds=model.COOLDOWN.total_seconds() + 1))
    device_report("3", {"switch": m.ON}, m.OFF, EVENT)
    assert [line.source for line in ctx.log.lines()] == [model.Log.REACT, model.Log.REACT]


def test_other_dev_logs_other_trigger(ctx, ruleset, device_report):
    ruleset(
        [
            *_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF),
            *_make(m.Devices(Light.DEN), "switch", m.ON, m.OFF),
        ],
        {"3": Light.LAMP, "2": Light.DEN},
    )
    device_report("3", {"switch": m.ON}, m.OFF)
    device_report("2", {"switch": m.ON}, m.OFF)
    assert [line.source for line in ctx.log.lines()] == [model.Log.REACT, model.Log.REACT]


def test_untargeted_ac_cmd_targets_ac_set(ctx, react_rules):
    rules = react_rules
    assert rules[4].rule.steps[0].command.subject == m.Devices(AC)


def test_targeted_action_goes_to_target(ctx, ruleset, dispatches, device_report):
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, target=m.Devices(Light.DEN)), {"3": Light.LAMP})
    device_report("3", {"switch": m.ON}, m.OFF)
    assert dispatches() == [(Light.DEN, m.OFF)]


def test_contact_open_triggers_immediate_rule(ctx, ruleset, dispatches):
    rule = _make(m.Devices(Light.LAMP), "contact", "open", m.AcState(m.ON, m.AcMode.FAN_ONLY, "low", temperature=75), target=m.Devices(AC))
    ruleset(rule, {"3": Light.LAMP})
    state = m.DeviceState(m.Device("3", "balcony door", "hubitat"), {"contact": "open"}, None)
    ctx.api.device_states.return_value = [state]
    deliver(ctx, m.Status(state.device, "contact", "closed", "open", hubitat.HubitatSource.HUBITAT))
    assert dispatches() == [(AC.BEDROOM, m.AcState(m.ON, m.AcMode.FAN_ONLY, "low", temperature=75))]


def test_if_clause_parses_dev_and_cond(ctx, react_rules):
    rules = react_rules
    assert rules[2].rule.steps[0].condition == em.And(model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(power=m.ON)))
    assert rules[3].rule.steps[0].condition == em.And(model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(m.ON, "cool")))


def test_set_clause_parses_explicit_target(ctx, react_rules):
    rules = react_rules
    assert rules[0].rule.steps[0].command.subject == m.Devices(Light.LAMP)
    assert rules[2].rule.steps[0].command.subject == m.Devices(AC.BEDROOM)


def test_target_must_match_action_kind():
    objects = {"device": SimpleNamespace(enums={"Light": Light, "AC": AC})}
    with pytest.raises(ValueError):
        react._parse_target("Light.DEN", m.AcState(m.ON, m.AcMode.COOL, "low", temperature=75), objects)
    with pytest.raises(ValueError):
        react._parse_target("AC", m.STOP, objects)


def test_if_clause_covers_lights_and_casts(ctx, react_rules):
    rules = react_rules
    assert rules[5].rule.steps[0].condition == em.And(em.Eq(model.MqttDeviceSubject(Light.DEN, "switch"), m.ON))
    assert rules[6].rule.steps[0].condition == em.And(em.Eq(model.CastSubject(Chromecast.KITCHEN), "playing"))


def test_motion_trigger_with_target_no_if(ctx, react_rules):
    # regression: docopt's optional-group matching lets the bracketed `if <device> is
    # <condition>` absorb a stray token even without the literal if/is present, which
    # made a bare `set <target> <action>` (no if step) misparse as `set <action>`
    rules = react_rules
    assert rules[7].condition == model.Transition(model.MqttDeviceSubject(Sensor.HALL, "motion"), "active")
    assert rules[7].rule.steps[0].condition == em.And()
    assert rules[7].rule.steps[0].command == em.Command(m.Devices(Light.LAMP), m.ON)


def test_if_ac_state_gates_immediate_rule(ctx, ruleset, dispatches, ac_report):
    cond = model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(power=m.ON))
    rule = _make(
        m.Devices(Light.LAMP), "contact", "open", m.AcState(m.ON, m.AcMode.FAN_ONLY, "low", temperature=75), target=m.Devices(AC), cond=cond
    )
    ruleset(rule, {"3": Light.LAMP})
    state = m.DeviceState(m.Device("3", "balcony door", "hubitat"), {"contact": "open"}, None)
    ctx.api.device_states.return_value = [state]
    ac_report(m.AcState(power=m.OFF))
    deliver(ctx, m.Status(state.device, "contact", "closed", "open", hubitat.HubitatSource.HUBITAT))
    ctx.api.dispatch.assert_not_called()
    assert texts(ctx) == []
    ac_report(m.AcState(m.ON, "cool"))
    deliver(ctx, m.Status(state.device, "contact", "closed", "open", hubitat.HubitatSource.HUBITAT))
    assert dispatches() == [(AC.BEDROOM, m.AcState(m.ON, m.AcMode.FAN_ONLY, "low", temperature=75))]


@pytest.mark.parametrize(
    "ac_state, fires", [(m.AcState(m.ON, "cool"), True), (m.AcState(m.ON, "fan_only"), False), (m.AcState(power=m.ON), True)]
)
def test_if_ac_cool_gates_delayed_rule(ctx, ac_state, fires, ruleset, deferred_run, device_report, ac_report):
    cond = model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(m.ON, "cool"))
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, delay=10, cond=cond), {"3": Light.LAMP})
    ac_report(ac_state)
    device_report("3", {"switch": m.ON}, m.OFF)
    [job] = _queued_react(ctx)
    ctx.frozen.move_to(job.run_at)
    deferred_run()
    assert ctx.api.dispatch.called is fires


@pytest.mark.parametrize("playback, fires", [(m.Playback.PLAYING, True), (m.Playback.STOPPED, False)])
def test_if_cast_playing_gates_delayed_rule(ctx, playback, fires, ruleset, deferred_run, device_report):
    cond = em.Eq(model.CastSubject(Chromecast.KITCHEN), "playing")
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, delay=10, cond=cond), {"3": Light.LAMP})
    ctx.api.sound_states.return_value = (m.SoundState(Chromecast.KITCHEN, None, 30, playback),)
    device_report("3", {"switch": m.ON}, m.OFF)
    [job] = _queued_react(ctx)
    ctx.frozen.move_to(job.run_at)
    deferred_run()
    assert ctx.api.dispatch.called is fires


@pytest.mark.parametrize("desk, fires", [(m.ON, True), (m.OFF, False)])
def test_if_light_on_gates_delayed_rule(ctx, desk, fires, ruleset, deferred_run, device_report):
    cond = em.Eq(model.MqttDeviceSubject(Light.DEN, "switch"), m.ON)
    ruleset(_make(m.Devices(Light.LAMP), "switch", m.ON, m.OFF, delay=10, cond=cond), {"3": Light.LAMP})
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("2", "desk", "hubitat"), {"switch": desk}, None)]
    device_report("3", {"switch": m.ON}, m.OFF)
    [job] = _queued_react(ctx)
    ctx.frozen.move_to(job.run_at)
    deferred_run()
    assert ctx.api.dispatch.called is fires


def test_reader_resolves_ac_playback_and_attr(ctx, ac_report):
    ac_report(m.AcState(m.ON, "cool"))
    ctx.api.sound_states.return_value = (m.SoundState(Chromecast.KITCHEN, "s", 30, m.Playback.PLAYING),)
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("2", "desk", "hubitat"), {"switch": m.ON}, None)]
    read = plugins._reader(ctx)
    assert read(model.AcSubject(AC.BEDROOM)) == m.AcState(m.ON, "cool")
    assert read(model.CastSubject(Chromecast.KITCHEN)) == "playing"
    assert read(model.MqttDeviceSubject(Light.DEN, "switch")) == m.ON


def test_reader_calls_fn(ctx):
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("5", "sensor", "hubitat"), {"temperature": 77, "humidity": 60}, None)]
    read = plugins._reader(ctx)
    assert read(_dewpoint_of(Sensor.HALL)) == pytest.approx(62.1, abs=0.2)
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("5", "sensor", "hubitat"), {"temperature": "77", "humidity": "60"}, None)]
    assert read(_dewpoint_of(Sensor.HALL)) == pytest.approx(62.1, abs=0.2)
    ctx.api.device_states.return_value = [m.DeviceState(m.Device("5", "sensor", "hubitat"), {"humidity": 60}, None)]
    assert read(_dewpoint_of(Sensor.HALL)) is None
    ctx.api.device_states.return_value = []
    assert read(_dewpoint_of(Sensor.HALL)) is None


@pytest.mark.parametrize("value, inside", [(65.9, False), (66, True), (119.9, True), (120, False)])
def test_range_half_open(value, inside):
    assert model.Range(m.OutsideTemperatureSubject(), 66, 120).holds(engine.Runtime(UTC).world(lambda subject: value)) is inside


def test_ac_is():
    cool = model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(m.ON, "cool"))
    assert cool.holds(engine.Runtime(UTC).world(lambda subject: m.AcState(m.ON, "cool", "low", 72)))
    assert not cool.holds(engine.Runtime(UTC).world(lambda subject: m.AcState(m.ON, "fan_only", "low", 72)))
    assert not cool.holds(engine.Runtime(UTC).world(lambda subject: None))


def test_ac_turns_parses(ctx):
    ctx.config.plugin_configs = plugin_config(react, "react_ac")
    rules = react.setup(ctx)
    state = model.MqttDeviceSubject(AC.BEDROOM, "state")
    assert rules[0].condition == model.Transition(state, m.AcState(power=m.ON))
    assert rules[0].cancel == em.Changed(state)
    assert rules[0].rule.steps[0].condition == em.And(em.Eq(model.MqttDeviceSubject(Sensor.HALL, "contact"), "open"))
    assert rules[0].rule.steps[0].command == em.Command(m.Devices(AC), m.AcState(m.ON, m.AcMode.FAN_ONLY, "low"))
    assert rules[1].condition == model.Transition(state, m.AcState(m.ON, m.AcMode.FAN_ONLY, "low"))
    assert rules[1].rule.steps[0].condition == em.And(model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(m.ON, "cool", "low", 72)))


def test_ac_turns_on_fires_once(ctx, ruleset, dispatches):
    rule = _make(m.Devices(AC.BEDROOM), "state", m.AcState(power=m.ON), m.AcState(m.ON, m.AcMode.FAN_ONLY, "low"), target=m.Devices(AC))
    ruleset(rule, {"clip-1": AC.BEDROOM})
    device = m.Device("clip-1", "living", "lg_ac")
    deliver(ctx, m.Status(device, "state", m.AcState(power=m.OFF), m.AcState(m.ON, "cool", "low", 72), "lg_ac"))
    assert dispatches() == [(AC.BEDROOM, m.AcState(m.ON, m.AcMode.FAN_ONLY, "low"))]
    ctx.api.dispatch.reset_mock()
    deliver(ctx, m.Status(device, "state", m.AcState(m.ON, "cool", "low", 72), m.AcState(m.ON, "cool", "low", 74), "lg_ac"))
    ctx.api.dispatch.assert_not_called()


def test_range_rule_parses_exprs(ctx):
    ctx.config.plugin_configs = plugin_config(react, "react_range")
    rules = react.setup(ctx)
    # A bare attribute reads the device directly; only a named formula needs evaluating.
    temp = model.MqttDeviceSubject(Sensor.HALL, "temperature")
    dewpoint = _dewpoint_of(Sensor.HALL)
    assert rules[0].condition == em.Changed(model.Device(Sensor.HALL))
    assert rules[0].rule.steps[0].condition == em.And(model.Range(temp, 68, 75, edge=True))
    assert rules[0].rule.steps[0].command == em.Command(m.Devices(AC), m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72))
    assert rules[1].rule.steps[0].condition == em.And(em.And(model.Present(("alice", "bob")), model.Range(dewpoint, 50, 60, edge=True)))
    assert rules[2].rule.steps[0].condition == em.And(em.And(em.Eq(m.AnyoneSubject(), True), model.Range(dewpoint, 59, 104, edge=True)))
    assert rules[3].rule.steps[0].condition == em.And(
        em.And(model.AcIs(model.AcSubject(AC.BEDROOM), m.AcState(power=m.ON)), model.Range(dewpoint, 0, 55, edge=True))
    )
    assert rules[4].rule.steps[0].condition == em.And(
        em.And(model.Range(temp, 75, 100, edge=True), model.Range(m.OutsideTemperatureSubject(), 66, 120))
    )


@pytest.mark.parametrize("temperature, fires", [(70, True), (80, False)])
def test_temp_entering_range_sets_ac(ctx, temperature, fires, ruleset, device_report):
    ac = m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72)
    ruleset(_make_range(Sensor.HALL, model.MqttDeviceSubject(Sensor.HALL, "temperature"), 68, 75, m.Devices(AC), ac), {"5": Sensor.HALL})
    device_report(Sensor.HALL.value, {"temperature": temperature})
    assert ctx.api.dispatch.called is fires


def test_range_fires_only_on_entry(ctx, ruleset, dispatches, device_report):
    ac = m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72)
    ruleset(_make_range(Sensor.HALL, model.MqttDeviceSubject(Sensor.HALL, "temperature"), 68, 75, m.Devices(AC), ac), {"5": Sensor.HALL})
    device_report(Sensor.HALL.value, {"temperature": 70})
    assert dispatches() == [(AC.BEDROOM, ac)]  # AC comes on

    ctx.api.dispatch.reset_mock()
    ctx.frozen.move_to(_past_cooldown(1))
    device_report(Sensor.HALL.value, {"temperature": 71})
    ctx.api.dispatch.assert_not_called()

    ctx.frozen.move_to(_past_cooldown(2))
    device_report(Sensor.HALL.value, {"temperature": 80})  # genuinely leaves the range
    ctx.api.dispatch.assert_not_called()

    ctx.frozen.move_to(_past_cooldown(3))
    device_report(Sensor.HALL.value, {"temperature": 71})  # and re-enters
    assert dispatches() == [(AC.BEDROOM, ac)]


def test_range_fires_after_cooldown(ctx, ruleset, dispatches, device_report):
    ac_on = m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72)
    ac_off = m.AcState(m.OFF)

    subject = model.MqttDeviceSubject(Sensor.HALL, "temperature")
    ruleset(
        (
            _make_range(Sensor.HALL, subject, 68, 75, m.Devices(AC), ac_on, cooldown=timedelta(seconds=5))
            + _make_range(Sensor.HALL, subject, 76, 100, m.Devices(AC), ac_off, cooldown=timedelta(seconds=5))
        ),
        {"5": Sensor.HALL},
    )

    ctx.frozen.move_to(NOW)
    device_report(Sensor.HALL.value, {"temperature": 70}, 60)
    device_report(Sensor.HALL.value, {"temperature": 80}, 70)
    assert dispatches() == [(AC.BEDROOM, ac_on), (AC.BEDROOM, ac_off)]
    assert ctx.scheduler.jobs(m.Queue.ADHOC) == []

    ctx.api.dispatch.reset_mock()
    ctx.frozen.move_to(NOW + timedelta(seconds=4))
    device_report(Sensor.HALL.value, {"temperature": 70}, 80)
    ctx.api.dispatch.assert_not_called()  # still inside the cooldown: nothing fires, nothing is scheduled
    assert ctx.scheduler.jobs(m.Queue.ADHOC) == []

    ctx.frozen.move_to(NOW + timedelta(seconds=6))
    device_report(Sensor.HALL.value, {"temperature": 70}, 80)
    assert dispatches() == [(AC.BEDROOM, ac_on)]


@pytest.mark.parametrize("humidity, fires", [(60, True), (20, False)])
def test_dewpoint_in_range_sets_ac(ctx, humidity, fires, ruleset, device_report):
    ac = m.AcState(m.ON, m.AcMode.FAN_ONLY, "low", temperature=70)
    ruleset(_make_range(Sensor.HALL, _dewpoint_of(Sensor.HALL), 59, 64, m.Devices(AC), ac), {"5": Sensor.HALL})
    device_report(Sensor.HALL.value, {"temperature": 77, "humidity": humidity})
    assert ctx.api.dispatch.called is fires


@pytest.mark.parametrize(
    "people, home, fires",
    [(("alice", "bob"), set(), False), (("alice", "bob"), {"alice"}, True), (m.Anyone(), set(), False), (m.Anyone(), {"bob"}, True)],
)
def test_presence_gates_range_rule(ctx, people, home, fires, ruleset, device_report):
    ac = m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72)
    ruleset(
        _make_range(Sensor.HALL, model.MqttDeviceSubject(Sensor.HALL, "temperature"), 68, 75, m.Devices(AC), ac, people=people),
        {"5": Sensor.HALL},
    )
    ctx.api.present_names.return_value = home
    device_report(Sensor.HALL.value, {"temperature": 70})
    assert ctx.api.dispatch.called is fires


def test_each_line_keeps_pause(ctx, react_rules):
    groups = ctx.plugin_state[react].groups
    assert groups["Lights off"] == model.Group((react_rules[0], react_rules[1]), timedelta(minutes=10))
    assert groups["Desk cools"].pause == timedelta(minutes=30)


def test_disabled_rule_expires_after_pause(react_rules):
    state = model.State((), {"Lights off": model.Group((react_rules[0],), timedelta(minutes=10))}, {react_rules[0]: "Lights off"})
    state.disabled["Lights off"] = NOW + timedelta(minutes=10)
    assert plugins.is_disabled(state, react_rules[0], NOW + timedelta(minutes=9))
    assert not plugins.is_disabled(state, react_rules[0], NOW + timedelta(minutes=10))
    assert not state.disabled


def test_wake_clears_sleeping_rule(ctx, react_rules):
    state = ctx.plugin_state[react]
    ActiveTrigger.set(TRIGGER)
    until = plugins.sleep(ctx, "Lights off")
    assert until == NOW + timedelta(minutes=10)
    assert plugins.disabled_until(state, "Lights off", NOW) == until
    plugins.wake(ctx, "Lights off")
    assert not plugins.is_disabled(state, react_rules[0], NOW)
    assert plugins.disabled_until(state, "Lights off", NOW) is None


@pytest.fixture
def flask_client(ctx, react_rules):
    app = Flask(__name__)
    app.orc = ctx  # type: ignore[attr-defined]
    app.register_blueprint(web.react_bp)
    return app.test_client()


def test_rules_endpoint_groups_rules_by_name(flask_client, react_rules):
    body = flask_client.get("/").get_json()
    assert [r["name"] for r in body["rules"]] == [
        "Lights off",
        "Desk cools",
        "Desk stops AC",
        "Lamp cools",
        "Lamp off with desk",
        "Lamp off while playing",
        "Motion lamp",
    ]
    assert all(r["sleeping_until"] is None for r in body["rules"])


def test_sleep_endpoint_disables_rules_and_logs(flask_client, ctx, react_rules):
    response = flask_client.get("/Lights%20off/sleep?sleeping=1")
    until = NOW + timedelta(minutes=10)
    assert (response.status_code, response.get_json()) == (200, {"sleeping_until": until.isoformat()})
    state = ctx.plugin_state[react]
    assert plugins.is_disabled(state, react_rules[0], NOW) and plugins.is_disabled(state, react_rules[1], NOW)
    assert not plugins.is_disabled(state, react_rules[2], NOW)
    assert flask_client.get("/").get_json()["rules"][0]["sleeping_until"] == until.isoformat()
    assert texts(ctx)[-1] == "`Lights off` sleeping until 15:10"


def test_wake_endpoint_enables_rule_and_logs(flask_client, ctx, react_rules):
    ctx.plugin_state[react].disabled["Desk stops AC"] = NOW + timedelta(minutes=10)
    assert flask_client.get("/Desk%20stops%20AC/sleep?sleeping=0").get_json() == {"sleeping_until": None}
    assert not plugins.is_disabled(ctx.plugin_state[react], react_rules[3], NOW)
    assert texts(ctx)[-1] == "`Desk stops AC` awake"


def test_unknown_rule_404(flask_client):
    assert flask_client.get("/Nope/sleep?sleeping=1").status_code == 404


@pytest.mark.parametrize("case, error, message", _PAUSE_ERRORS, ids=[case for case, _, _ in _PAUSE_ERRORS])
def test_bad_pause_rejected(ctx, case, error, message):
    ctx.config.plugin_configs = plugin_config(react, case)
    with pytest.raises(error, match=message):
        react.setup(ctx)


def test_fn_args_resolve(ctx):
    namespace = react.build_namespace(Sensor.HALL, DEVICE_ENUMS)
    dewpoint = namespace["dewpoint"]
    assert namespace["self"] == m.Devices(Sensor.HALL)
    assert dewpoint(namespace["Sensor"].HALL, "temperature", "humidity").args[0] == m.Devices(Sensor.HALL)
    assert dewpoint(namespace["Sensor"], "temperature", "humidity").args[0] == m.Devices(Sensor)
    with pytest.raises(ValueError, match="attribute, not a device"):
        dewpoint(namespace["temperature"], "humidity")


def test_phrases_expand_to_same_cond(ctx):
    ctx.config.plugin_configs = plugin_config(react, "react_phrase")
    phrased, inline = react.setup(ctx)
    assert phrased.rule.steps[0].condition == inline.rule.steps[0].condition


def test_phrase_name_cannot_repeat(ctx):
    ctx.config.plugin_configs = plugin_config(react, "react_phrase_duplicate")
    with pytest.raises(ConfigError, match="already taken"):
        react.setup(ctx)


def _world_read(mock):
    def read(subject):
        match subject:
            case m.PersonSubject(name):
                return name in mock.api.present_names()
            case m.AnyoneSubject():
                return bool(mock.api.present_names())
            case _:
                raise KeyError(subject)

    return read


def _make(devices, attribute, state, action, target=None, delay=None, cond=None):
    cond = cond or em.And()
    span = timedelta(minutes=delay) if delay else timedelta()
    watches = []
    for source in devices.all():
        command = em.Command(target or m.Devices(source), action)
        trigger = model.Transition(model.MqttDeviceSubject(source, attribute), state)
        watches.append(em.Watch(trigger, em.Rule((em.Step(cond, command),), name="rule"), span, model.COOLDOWN))
    return watches


def _dewpoint_of(sensor):
    return model.FormulaSubject(react.FUNCTIONS["dewpoint"], (m.Devices(sensor), "temperature", "humidity"))


def _make_range(sensor, subject, low, high, target, action, people=None, cooldown=model.COOLDOWN):
    watched = []
    if isinstance(people, m.Anyone):
        watched.append(em.Eq(m.AnyoneSubject(), True))
    elif people:
        watched.append(model.Present(people))
    watched.append(model.Range(subject, low, high, edge=True))
    command = em.Command(target, action)
    rule = em.Rule((em.Step(em.And(*watched), command),), name="rule")
    return [em.Watch(em.Changed(model.Device(sensor)), rule, cooldown=cooldown)]


def _past_cooldown(steps):
    return NOW + timedelta(seconds=steps * (model.COOLDOWN.total_seconds() + 1))


def test_rules_endpoint_reports_fresh_cooldown(flask_client, react_rules, device_report):
    device_report("3", {"switch": m.ON}, m.OFF)
    rules = {r["name"]: r for r in flask_client.get("/").get_json()["rules"]}
    assert rules["Lights off"]["cooling_until"] == (NOW + timedelta(minutes=10)).isoformat()
    assert rules["Desk cools"]["cooling_until"] is None


def test_cooldown_ends_after_window(ctx, react_rules, device_report):
    device_report("3", {"switch": m.ON}, m.OFF)
    state = ctx.plugin_state[react]
    assert plugins.cooling_until(state, "Lights off", NOW + timedelta(minutes=11)) is None


def test_rules_endpoint_reports_pending_run(flask_client, ctx, react_rules, device_report, deferred_run):
    device_report("3", {"switch": m.ON}, m.OFF)
    rules = {r["name"]: r for r in flask_client.get("/").get_json()["rules"]}
    assert rules["Lights off"]["delayed_until"] == (NOW + timedelta(minutes=10)).isoformat()
    deferred_run()
    assert flask_client.get("/").get_json()["rules"][0]["delayed_until"] is None


def _crossings(condition, values):
    runtime = engine.Runtime(UTC)
    rule = em.Rule((em.Step(condition, em.Command(m.OutsideTemperatureSubject(), 1)),), name="rule")
    fired = []
    for value in values:
        (outcome,) = runtime.evaluate([rule], read=lambda subject, value=value: value, force=True)
        fired.append(isinstance(outcome, em.Report))
    return fired


def test_crossed_up_fires_once_per_rise():
    up = model.CrossedUp(m.OutsideTemperatureSubject(), 55, 52)
    assert _crossings(up, [50, 53, 56, 54, 56, 57]) == [False, False, True, False, False, False]
    assert _crossings(up, [50, 56, 51, 56]) == [False, True, False, True]


def test_crossed_down_fires_once_per_fall():
    down = model.CrossedDown(m.OutsideTemperatureSubject(), 55, 52)
    assert _crossings(down, [57, 54, 51, 53, 51]) == [False, False, True, False, False]
    assert _crossings(down, [57, 51, 56, 51]) == [False, True, False, True]


def test_crossed_waits_to_be_armed():
    up = model.CrossedUp(m.OutsideTemperatureSubject(), 55, 52)
    assert _crossings(up, [53, 56]) == [False, False]  # starts undecided inside the dead band
    assert _crossings(model.CrossedUp(m.OutsideTemperatureSubject(), 55, 52), [None, "x", 51, 56]) == [False, False, False, True]


def test_crossed_down_skips_missing_reading():
    down = model.CrossedDown(m.OutsideTemperatureSubject(), 55, 52)
    assert _crossings(down, [57, None, 51, 57]) == [False, False, True, False]  # outage keeps the armed state


def test_range_none_is_outside():
    assert model.Range(m.OutsideTemperatureSubject(), 66, 120).holds(engine.Runtime(UTC).world(lambda subject: None)) is False


def test_crossed_thresholds_any_order_not_equal():
    up = model.CrossedUp(m.OutsideTemperatureSubject(), 52, 55)
    assert (up.high, up.low) == (55, 52)
    with pytest.raises(ValueError, match="both 55"):
        model.CrossedUp(m.OutsideTemperatureSubject(), 55, 55)


def test_crossed_conds_parse_in_vocab(ctx):
    built = react._eval("CrossedUp(Outside.temperature, 55, 52)", {**react.VOCABULARY})
    assert isinstance(built, model.CrossedUp) and (built.high, built.low) == (55, 52)


def test_crossed_up_in_cooldown_waits_next_rise(ctx, ruleset, dispatches, device_report):
    ac = m.AcState(m.ON, m.AcMode.COOL, "low", temperature=72)
    subject = model.MqttDeviceSubject(Sensor.HALL, "temperature")
    command = em.Command(m.Devices(AC), ac)
    rule = em.Rule((em.Step(em.And(model.CrossedUp(subject, 55, 52)), command),), name="rule")
    ruleset([em.Watch(em.Changed(model.Device(Sensor.HALL)), rule, cooldown=timedelta(seconds=5))], {"5": Sensor.HALL})

    ctx.frozen.move_to(NOW)
    device_report(Sensor.HALL.value, {"temperature": 50}, 60)
    device_report(Sensor.HALL.value, {"temperature": 56}, 50)
    assert dispatches() == [(AC.BEDROOM, ac)]

    ctx.api.dispatch.reset_mock()
    ctx.frozen.move_to(NOW + timedelta(seconds=2))
    device_report(Sensor.HALL.value, {"temperature": 51}, 56)
    device_report(Sensor.HALL.value, {"temperature": 56}, 51)
    ctx.api.dispatch.assert_not_called()  # crossed again, but still inside the cooldown

    ctx.frozen.move_to(NOW + timedelta(seconds=6))
    device_report(Sensor.HALL.value, {"temperature": 57}, 56)
    ctx.api.dispatch.assert_not_called()  # the held crossing is not offered again once the cooldown ends

    device_report(Sensor.HALL.value, {"temperature": 50}, 57)
    device_report(Sensor.HALL.value, {"temperature": 56}, 50)
    assert dispatches() == [(AC.BEDROOM, ac)]


def test_unsaid_field_ac_watches_separate_keys():
    subject = model.AcSubject(AC.BEDROOM)
    loose, tight = model.AcIs(subject, m.AcState(power=m.ON)), model.AcIs(subject, m.AcState(m.ON, "cool"))
    assert len({loose: "loose", tight: "tight"}) == 2
