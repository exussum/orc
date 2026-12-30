from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol, TypedDict
from typing import cast as typed

from orc_engine import model as em

import orc_extras.react
from orc.kernel import cast
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import each
from orc.kernel.loader import DeviceTable, ac_state, load_plugin_config
from orc.model import (
    OFF,
    ON,
    AcState,
    AnyoneSubject,
    AppContext,
    DeviceEnum,
    Devices,
    OutsideTemperatureSubject,
)
from orc_extras.react import model, plugins
from orc_extras.react.model import (
    TRIGGERS,
    AcIs,
    AcSubject,
    CastSubject,
    CrossedDown,
    CrossedUp,
    Device,
    FormulaSubject,
    MqttDeviceSubject,
    Present,
    Range,
    Transition,
)
from orc_extras.react.web import react_bp

CONFIG = "orc_extras/react"
_OPTIONS = "[--delay=<seconds>] [--pause=<minutes>] [--cooldown=<seconds>]"
GRAMMAR = f"""
phrase <name> <condition>...
react <name> <devices> turns <to> [if <condition>...] set <action> {_OPTIONS}
react <name> <devices> turns <to> [if <condition>...] set <target> <action> {_OPTIONS}
react <name> <devices> if <condition>... set <action> {_OPTIONS}
react <name> <devices> if <condition>... set <target> <action> {_OPTIONS}
"""
_ERR_BUILD = "react condition {!r}: {}"
_ERR_CONDITION = "react condition {!r} is not a condition"
_WHOLE_DEVICE: Mapping[str, Callable[[DeviceEnum], em.Subject]] = {"Chromecast": CastSubject, "AC": AcSubject}


class _Objects(TypedDict):
    device: DeviceTable
    phrase: dict[str, str]
    react: list[model.Reaction]


class _PhraseLine(Protocol):
    name: str
    condition: list[str]


class _ReactLine(Protocol):
    name: str
    devices: str
    to: str | None
    condition: list[str] | None
    target: str | None
    action: str
    delay: int | None
    pause: int | None
    cooldown: int | None


def declare(config: object) -> Declaration:
    return Declaration(setup=[setup], blueprints={"rules": react_bp}, scripts=[Path(__file__).parent / "static" / "react.js"])


def setup(ctx: AppContext) -> tuple[em.Watch[Devices], ...]:
    cfg = load_plugin_config(
        CONFIG,
        ctx.config,
        GRAMMAR,
        serializers={
            "phrase": each(_phrase, default=dict),
            "react": each(_rule, default=list, types={"delay": int, "pause": int, "cooldown": int}),
        },
    )
    reactions: list[model.Reaction] = cfg.react
    watches = tuple(reaction.watch for reaction in reactions)
    groups = _group(reactions)
    ctx.plugin_memory[orc_extras.react] = model.State(
        watches, groups, {watch: name for name, group in groups.items() for watch in group.watches}
    )
    sources = {reaction.source.value: reaction.source for reaction in reactions}
    ctx.api.add_listener(partial(plugins._on_event, ctx, sources))
    return watches


def build_namespace(source: DeviceEnum, types: Mapping[str, type[DeviceEnum]]) -> _Namespace:
    bound: dict[str, object] = dict(VOCABULARY)
    bound.update({name: _Type(name, enum) for name, enum in types.items()})
    bound["self"] = Devices(source)
    bound.update({name: _call(function) for name, function in FUNCTIONS.items()})
    return _Namespace(source, bound)


class _Device:
    def __init__(self, device: DeviceEnum) -> None:
        self.device = device

    def __getattr__(self, attribute: str) -> MqttDeviceSubject:
        return MqttDeviceSubject(self.device, attribute)


class _Type:
    def __init__(self, name: str, enum: type[DeviceEnum]) -> None:
        self.name, self.enum = name, enum

    def __getattr__(self, member: str) -> _Device | em.Subject:
        if (subject := _WHOLE_DEVICE.get(self.name)) is not None:
            return subject(self.enum[member])
        return _Device(self.enum[member])


class _Namespace(dict[str, object]):
    def __init__(self, source: DeviceEnum, bound: Mapping[str, object]) -> None:
        super().__init__(bound)
        self._source = source

    def __missing__(self, name: str) -> MqttDeviceSubject:
        return MqttDeviceSubject(self._source, name)


def _group(reactions: Iterable[model.Reaction]) -> dict[str, model.Group]:
    groups: dict[str, model.Group] = {}
    for reaction in reactions:
        found = groups.get(reaction.name)
        if found is None:
            groups[reaction.name] = model.Group((reaction.watch,), reaction.pause)
        elif found.pause != reaction.pause:
            raise ValueError(f"react {reaction.name!r}: every line sharing a name needs the same --pause")
        else:
            groups[reaction.name] = found._replace(watches=(*found.watches, reaction.watch))
    return groups


def _pause(minutes: int | None) -> timedelta:
    if minutes is None:
        return model.DEFAULT_PAUSE
    elif minutes <= 0:
        raise ValueError(f"Invalid --pause {minutes!r}: expected a positive number of minutes")
    return timedelta(minutes=minutes)


def _cooldown(seconds: int | None) -> timedelta:
    if seconds is None:
        return model.COOLDOWN
    elif seconds <= 0:
        raise ValueError(f"Invalid --cooldown {seconds!r}: expected a positive number of seconds")
    return timedelta(seconds=seconds)


def _phrase(objects: _Objects, args: _PhraseLine) -> None:
    if args.name in objects["phrase"]:
        raise ValueError(f"react phrase {args.name!r}: that name is already taken")
    objects["phrase"][args.name] = " ".join(args.condition)


def _rule(objects: _Objects, args: _ReactLine) -> None:
    types = objects["device"].enums
    target, action = _parse_target(args.target, cast.state(args.action), types)
    delay = timedelta(seconds=args.delay) if args.delay else timedelta()
    pause = _pause(args.pause)
    condition = " ".join(args.condition) if args.condition else None
    for source in cast.resolve_device(args.devices, types).all():
        guards = [_build(source, condition, types, objects["phrase"])] if condition else []
        if args.to is None:
            trigger: em.Condition = em.Changed(Device(source))
            cancel: em.Condition = em.NEVER
        else:
            # A pending command is dropped the moment that attribute changes again, so a light
            # switched off by hand is not switched off again when the delay elapses.
            to: em.Value = args.to
            if isinstance(source, types.get("AC", ())):
                subject, to = MqttDeviceSubject(source, "state"), _ac_state(args.to)
            else:
                subject = MqttDeviceSubject(source, _attribute(args.to))
            trigger = model.Transition(subject, to)
            cancel = em.Changed(subject)
        command = em.Command(target or Devices(source), action)
        rule = em.Rule((em.Step(em.And(*guards), command),))
        watch = em.Watch(trigger, rule, delay, _cooldown(args.cooldown), cancel)
        objects["react"].append(model.Reaction(watch, pause, args.name, source))


def _parse_target(target: str | None, action: em.Value, types: Mapping[str, type[DeviceEnum]]) -> tuple[Devices | None, em.Value]:
    if target is None:
        if not isinstance(action, AcState):
            return None, action
        elif (ac_cls := types.get("AC")) is None:  # a defined-but-empty AC enum is falsy yet still a valid target
            raise ValueError(f"AC command {action} requires an AC device type")
        return Devices(ac_cls), action
    devices = cast.resolve_device(target, types)
    return devices, ac_state(devices.all(), action, types, source=target)


def _attribute(to: str) -> str:
    if (attribute := TRIGGERS.get(to)) is None:
        raise ValueError(f"Invalid trigger state {to!r}: expected one of {sorted(TRIGGERS)}")
    return attribute


def _ac_state(value: str) -> AcState:
    state = AcState(power=value) if value in (ON, OFF) else cast.state(value)
    if not isinstance(state, AcState):
        raise ValueError(f"Invalid AC state {value!r}: expected on, off, or ac:mode[:fan[:temp]]")
    return state


def _build(source: DeviceEnum, text: str, types: Mapping[str, type[DeviceEnum]], phrases: Mapping[str, str]) -> em.Condition:
    namespace = build_namespace(source, types)
    namespace["Phrase"] = built = SimpleNamespace()
    for name, phrase in phrases.items():
        setattr(built, name, _eval(phrase, namespace))
    return _eval(text, namespace)


def _eval(text: str, namespace: dict[str, object]) -> em.Condition:
    bare: dict[str, dict[str, object]] = {"__builtins__": {}}
    try:
        built: object = eval(text, bare, namespace)  # noqa: S307  # nosemgrep: python.lang.security.audit.eval-detected.eval-detected
    except Exception as exc:
        raise ValueError(_ERR_BUILD.format(text, exc)) from exc
    if not isinstance(built, em.Condition):
        raise ValueError(_ERR_CONDITION.format(text))
    return built


def _ac_is(subject: AcSubject, state: str) -> AcIs:
    return AcIs(subject, _ac_state(state))


def _became(*args: object) -> Transition:
    match args:
        case (subject, state):
            return Transition(typed("MqttDeviceSubject", subject), state)
        case (state,) if state in TRIGGERS:
            raise ValueError(f"Became({state!r}) needs the attribute too; write Became(<attribute>, {state!r})")
    raise ValueError(f"Became{args!r}: expected Became(<attribute>, <state>)")


class _Call(Protocol):
    def __call__(self, *args: object) -> FormulaSubject: ...


def _call(function: model.Formula) -> _Call:
    def make(*args: object) -> FormulaSubject:
        resolved = tuple(_resolve(arg) for arg in args)
        return FormulaSubject(function, typed("tuple[Devices, str, str]", resolved))

    return make


def _resolve(arg: object) -> object:
    if isinstance(arg, _Device):
        return Devices(arg.device)
    elif isinstance(arg, _Type):
        return Devices(arg.enum)
    elif isinstance(arg, MqttDeviceSubject):
        raise ValueError(f"{arg.attribute!r} is an attribute, not a device; name the device or use self")
    return arg


def _dewpoint(ctx: AppContext, devices: Devices, temperature: str, humidity: str) -> float | None:
    values: list[float] = []
    for device in devices.all():
        found = ctx.api.device_state(str(device.value))
        attributes = found.attributes if found else {}
        if temperature in attributes and humidity in attributes:
            values.append(ctx.api.dewpoint(float(str(attributes[temperature])), float(str(attributes[humidity]))))
    return sum(values) / len(values) if values else None


FUNCTIONS: Mapping[str, model.Formula] = {"dewpoint": _dewpoint}


def _entered(subject: em.Subject, low: float, high: float) -> Range:
    return Range(subject, low, high, edge=True)


def _present(*names: str) -> Present:
    return Present(names)


def _playing(device: em.Subject) -> em.Eq:
    return em.Eq(device, "playing")


VOCABULARY: Mapping[str, object] = {
    "And": em.And,
    "Or": em.Or,
    "Not": em.Not,
    "Eq": em.Eq,
    "Has": em.Has,
    "In": em.In,
    "Never": em.Never,
    "Became": _became,
    "Range": Range,
    "Entered": _entered,
    "CrossedUp": CrossedUp,
    "CrossedDown": CrossedDown,
    "AcIs": _ac_is,
    "Present": _present,
    "Anyone": lambda: em.Eq(AnyoneSubject(), True),
    "Nobody": lambda: em.Eq(AnyoneSubject(), False),
    "Playing": _playing,
    "Outside": SimpleNamespace(temperature=OutsideTemperatureSubject()),
}
