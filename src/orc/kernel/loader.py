import os
import re
import typing
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import time, timedelta
from functools import partial
from types import ModuleType, SimpleNamespace
from typing import NamedTuple, Protocol, TypedDict

import command_cfg
from command_cfg import ConfigError
from orc_engine import cast as engine_cast
from orc_engine import model as em

from orc import model as m
from orc.collections import of_type
from orc.dal import interfaces
from orc.dal.push import webpush
from orc.kernel import cast
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import Kind, array, each, group, integer, module, number, scalar

_POLAR_LATITUDE = 65.7

CONFIG_VERSION = 11

_INCLUDE = re.compile(r"(\w+)(?:\s+-\s+(.+))?")

GRAMMAR = """
ad_hoc define <id> <name> [--snapshot=<minutes>] [--delay=<minutes>] [--section=<section>] [--no-reset] [<devices> <state>]
ad_hoc append <id> <devices> <state>
ad_hoc include <id> <command>

command define <name>
command append <name> <devices> <state>

remote <device> <button> <event> <action>

device define <type> [--sort=<n>]
device add <type> <id> <target> [--room=<room>] [--name=<name>]
device only <type> [<id> <target>] [--room=<room>] [--name=<name>] [--sort=<n>]
device seal <type>

group <id> <title>

button <id> <group> [--stripe-from=<stripe_from> --stripe-to=<stripe_to>]

person <name> <host> <mac>

plugin <name> <module> [--section=<section>] [--icon=<icon>]
plugin <name> <module> <function> --section=<section> [--icon=<icon>]

provider <owner> <service> <module>

room <name> <devices> <state>

routine define <id> <name> [--skip-replay]
routine append <id> <devices> <state> [--trigger-person=<person>] [--trigger-weather=<weather>]
routine include <id> <command> [--trigger-person=<person>] [--trigger-weather=<weather>]

setting <key> <value>

tag <person> <name>

theme <name> <routine> <time>

version <number>
"""


class DeviceRow(NamedTuple):
    name: str
    target: str
    room: str | None
    label: str


@dataclass
class DeviceTable:
    members: dict[str, list[DeviceRow]] = field(default_factory=dict)
    enums: dict[str, type[m.DeviceEnum]] = field(default_factory=dict)
    sorts: dict[str, int | None] = field(default_factory=dict)
    virtual_devices: set[m.DeviceEnum] = field(default_factory=set)


class Objects(TypedDict):
    """What the config's lines have parsed to so far, by the line's first word."""

    person: dict[str, list[m.Host]]
    device: DeviceTable
    command: dict[str, m.Commands]
    room: dict[str, em.Action[m.Devices]]
    ad_hoc: dict[str, m.AdhocAction]
    remote: tuple[m.Remote, ...]
    routine: dict[str, m.Routine]
    group: tuple[m.ButtonGroup, ...]
    button: tuple[m.SceneButton, ...]
    theme: dict[str, m.Theme]
    plugin: list[m.Plugin]
    provider: dict[str, dict[str, ModuleType]]
    setting: m.Settings | None
    tag: tuple[m.BleTag, ...]
    version: dict[str, int]


@dataclass
class Parsed:
    ad_hoc: dict[str, m.AdhocAction]
    enums: dict[str, type[m.DeviceEnum]]
    virtual_devices: set[m.DeviceEnum]
    button: tuple[m.SceneButton, ...]
    group: tuple[m.ButtonGroup, ...]
    person: tuple[m.Person, ...]
    plugin_modules: list[ModuleType]
    plugins: tuple[m.Plugin, ...]
    providers: dict[str, dict[str, ModuleType]]
    remote: tuple[m.Remote, ...]
    room: dict[str, em.Action[m.Devices]]
    routine: dict[str, m.Routine]
    setting: m.Settings
    tag: tuple[m.BleTag, ...]
    theme: dict[str, m.Theme]
    version: int | None
    services: dict[type[object], object] = field(default_factory=dict)


# The fields each line fills, named as in GRAMMAR.
class _RoomLine(Protocol):
    devices: str
    state: str
    name: str


class _CommandLine(Protocol):
    devices: str
    state: str
    define: bool
    name: str


class _RoutineLine(Protocol):
    devices: str
    state: str
    define: bool
    include: bool
    id: str
    name: str
    command: str
    skip_replay: bool
    trigger_person: str | None
    trigger_weather: str | None


class _AdHocLine(Protocol):
    define: bool
    include: bool
    id: str
    name: str
    command: str
    snapshot: int | None
    delay: int | None
    section: str | None
    no_reset: bool
    devices: str | None
    state: str | None


class _DeviceLine(Protocol):
    define: bool
    only: bool
    seal: bool
    type: str
    id: str
    target: str
    room: str | None
    name: str | None
    sort: int | None


class _RemoteLine(Protocol):
    device: str
    button: int
    event: str
    action: str


class _GroupLine(Protocol):
    id: str
    title: str


class _ButtonLine(Protocol):
    id: str
    group: str
    stripe_from: time | None
    stripe_to: time | None


class _PluginLine(Protocol):
    name: str
    module: ModuleType
    function: str | None
    section: str | None
    icon: str | None


class _ProviderLine(Protocol):
    owner: str
    service: str
    module: ModuleType


class _ThemeLine(Protocol):
    name: str
    routine: str
    time: time | str


class _VersionLine(Protocol):
    number: int


def parse_config(text: str, zigbee_config: m.HubDevices | None = None) -> Parsed:
    hub: m.HubDevices = {} if zigbee_config is None else zigbee_config
    serializers: dict[str, Kind] = {
        "person": group(m.Host),
        "device": each(
            partial(_device, hub),
            default=DeviceTable,
            types={"sort": int},
        ),
        "command": each(_named_command, default=dict),
        "room": each(_room, default=dict),
        "ad_hoc": each(_ad_hoc, default=dict, types={"snapshot": int, "delay": int}),
        "remote": each(_remote, default=tuple, types={"button": int}),
        "routine": each(_routine, default=dict),
        "group": each(_group, default=tuple),
        "button": each(_button, default=tuple, types={"stripe_from": engine_cast.clock, "stripe_to": engine_cast.clock}),
        "theme": each(_theme, default=dict, types={"time": cast.when}),
        "plugin": each(_plugin, default=list, types={"module": module}),
        "provider": each(_provider, default=dict, types={"module": module}),
        "setting": scalar(
            m.Settings.build,
            types={
                "lat": number,
                "long": number,
                "http_timeout": integer,
                "port": integer,
                "presence_hours": integer,
                "checkin_hours": integer,
                "sunset_lead_hours": integer,
                "warning_device": cast_device,
                "attention_device": cast_device,
                "emergency_device": cast_device,
            },
        ),
        "tag": array(m.BleTag),
        "version": each(_version, default=dict, types={"number": int}),
    }
    objects = typing.cast("Objects", command_cfg.load(text, GRAMMAR, serializers, variables=os.environ, define="let"))
    if unsealed := objects["device"].members.keys() - objects["device"].enums.keys():
        raise ConfigError(f"Device types defined but never sealed: {sorted(unsealed)}")
    return Parsed(
        ad_hoc=objects["ad_hoc"],
        enums=objects["device"].enums,
        virtual_devices=objects["device"].virtual_devices,
        button=objects["button"],
        group=objects["group"],
        person=tuple(m.Person(name, tuple(hosts)) for name, hosts in objects["person"].items()),
        plugin_modules=[p.module for p in objects["plugin"]],
        plugins=tuple(p for p in objects["plugin"] if p.section is not None),
        providers=objects["provider"],
        remote=objects["remote"],
        room=objects["room"],
        routine=objects["routine"],
        setting=objects["setting"] or m.Settings.build(),
        tag=objects["tag"],
        theme=objects["theme"],
        version=objects["version"].get("number"),
    )


def pick_services(declarations: Mapping[str, Declaration], overrides: dict[str, dict[str, ModuleType]]) -> dict[type[object], object]:
    picked: dict[str, NamedTuple] = {owner: declaration.services() for owner, declaration in declarations.items() if declaration.services}
    for owner, modules in overrides.items():
        if owner not in picked:
            raise ConfigError(f"No plugin line loads {owner!r}, or it has no services: expected one of {tuple(picked)}")
        service_names = picked[owner]._fields
        for name in modules:
            if name not in service_names:
                raise ConfigError(f"Unknown {owner} service {name!r} in provider line: expected one of {service_names}")
        picked[owner] = picked[owner]._replace(**modules)
    return {type(services): services for services in picked.values()}


def validate(config: Parsed) -> None:
    if config.version is None:
        raise ConfigError(f"Missing required line: version {CONFIG_VERSION}")
    for label, present, required in (
        ("routines", config.routine.keys(), ("ROUTINE_DEFAULT", "ROUTINE_RESET")),
        ("routine names", {r.name for r in config.routine.values()}, ("Reset",)),
        ("themes", config.theme.keys(), (m.THEME_WORK_DAY, m.THEME_DAY_OFF)),
    ):
        if missing := set(required) - present:
            raise ConfigError(f"Missing required {label}: {', '.join(sorted(missing))}")
    if unset := [key for key, value in zip(m.Settings._fields, config.setting, strict=True) if value in (None, "")]:
        raise ConfigError(f"Missing required settings: {', '.join(unset)}")
    if config.setting.emergency_routine not in config.routine:
        raise ConfigError(f"Unknown routine {config.setting.emergency_routine!r}: expected one of {tuple(config.routine)}")
    sun_timed = [e.routine.name for theme in config.theme.values() for e in theme.entries if e.when in (m.SUNRISE, m.SUNSET)]
    if sun_timed and abs(config.setting.lat) > _POLAR_LATITUDE:
        raise ConfigError(f"Latitude {config.setting.lat} has days without a sunrise or sunset: {', '.join(sun_timed)}")
    groups = {g.id for g in config.group}
    placeable = {id for id, routine in config.ad_hoc.items() if routine.section == "scene"}
    placeable |= {p.name for p in config.plugins if p.section == "scene"}
    for button in config.button:
        if button.id not in placeable:
            raise ConfigError(f"Unknown scene button {button.id!r}: expected one of {tuple(sorted(placeable))}")
        if button.group not in groups:
            raise ConfigError(f"Unknown group {button.group!r} for button {button.id!r}: expected one of {tuple(sorted(groups))}")
    names = tuple(person.name for person in config.person)
    for tag in config.tag:
        if tag.person not in names:
            raise ConfigError(f"Unknown person {tag.person!r} in tag line: expected one of {names}")
    for member in config.enums.get("Presence", ()):
        if member.value not in names:
            raise ConfigError(f"Unknown person {member.value!r} for Presence device {member.name!r}: expected one of {names}")
    push = typing.cast("interfaces.Services", config.services[interfaces.Services]).push
    if push is webpush and not config.setting.base_url.startswith("https://"):
        raise ConfigError(f"Web Push signs with base_url as its contact claim, which needs https://, got {config.setting.base_url!r}")


def check_secrets(secrets: m.Secrets, needs: Mapping[str, Callable[[str], object]]) -> dict[str, str]:
    values = typing.cast("dict[str, str]", vars(secrets)) | secrets.other
    problems: dict[str, str] = {}
    for name, shape in needs.items():
        value = values.get(name, "")
        if not value:
            problems[name] = "not set"
        else:
            try:
                shape(value)
            except ValueError:
                problems[name] = f"expected {shape.__qualname__}"
    return problems


def ac_state(members: tuple[m.DeviceEnum, ...], state: em.Value, enums: Mapping[str, type[m.DeviceEnum]], *, source: str) -> em.Value:
    ac_cls = enums.get("AC")
    acs = tuple(of_type(members, ac_cls)) if ac_cls else ()
    if acs and len(acs) != len(members):
        raise ValueError(f"AC devices take their own line, got {source!r}")
    elif isinstance(state, m.AcState) and len(acs) != len(members):
        raise ValueError(f"AC command {state} applies only to AC devices, got {source!r}")
    elif not isinstance(state, m.AcState) and acs and state not in (m.ON, m.OFF):
        raise ValueError(f"AC devices take an ac:mode[:fan[:temp]] command, 'on', or 'off', got {state!r}")
    elif acs and state in (m.ON, m.OFF):
        return m.AcState(power=state)
    return state


def cast_device(value: str, objects: Mapping[str, object]) -> m.DeviceEnum:
    return cast.resolve_device(value, typing.cast("DeviceTable", objects["device"]).enums).one()


def load_plugin_config(
    name: str,
    config: m.PluginConfigs,
    grammar: str,
    serializers: Mapping[str, Kind],
) -> SimpleNamespace:
    text = config.plugin_configs[name]
    # Seed the parse with the sealed device registry so device names resolve
    # in plugin configs the same way they do in the main config; a parse
    # from declare() runs before the registry exists and gets no devices.
    registry: m.Registry | None = getattr(config, "registry", None)
    known: dict[str, object] = {"device": DeviceTable(enums=dict(registry.devices.items()) if registry else {})}
    parsed: dict[str, object] = command_cfg.load(text, grammar, serializers, variables=os.environ, define="let", ctx=known)
    return SimpleNamespace(**parsed)


def _command(objects: Objects, on: str, state: str, tag: em.Condition | None = None) -> m.DeviceCommand:
    enums = objects["device"].enums
    devices = cast.resolve_device(on, enums)
    value = ac_state(devices.all(), cast.state(state), enums, source=on)
    return em.Command[em.Condition, m.Devices](devices, value, tag=tag)


def _condition(objects: Objects, args: _RoutineLine) -> em.Condition:
    person, weather = args.trigger_person, args.trigger_weather
    if person and weather:
        raise ValueError("A routine line takes --trigger-person or --trigger-weather, not both")
    elif weather:
        return m.Weather(m.WeatherCondition(weather))
    elif person is None:
        return em.And()
    elif person == "SYSTEM":
        return em.Always()
    elif person == "ANYONE":
        return m.Anyone()
    elif person in objects["person"]:
        return m.Present(person)
    else:
        raise ValueError(f"Unknown person {person!r}: expected one of {('SYSTEM', 'ANYONE', *objects['person'])}")


def _build_enum(objects: Objects, type_name: str, zigbee_config: m.HubDevices) -> type[m.DeviceEnum]:
    rows = objects["device"].members[type_name]
    for label, vals in (("names", [r.name for r in rows]), ("device id", [r.target for r in rows])):
        if duplicates := {v for v in vals if vals.count(v) > 1}:
            raise ValueError(f"Duplicate {label} in '{type_name}': {duplicates}")
    hub = type_name in ("Light", "Button", "Sensor")
    if hub:
        members = {name: (*zigbee_config.get(target, (uuid.uuid4().hex, frozenset())), room, label) for name, target, room, label in rows}
    else:
        members = {name: (target, frozenset(), room, label) for name, target, room, label in rows}
    # functional Enum API: mypy checks against the member-level __new__ rather than EnumMeta.__call__
    enum: type[m.DeviceEnum] = m.DeviceEnum(type_name, members, module="orc")  # type: ignore[call-arg,arg-type,assignment]
    if hub:
        objects["device"].virtual_devices.update(enum[name] for name, target, _, _ in rows if target not in zigbee_config)
    if (sort := objects["device"].sorts.get(type_name)) is not None:
        enum._sort = sort
    return enum


def _device(zigbee_config: m.HubDevices, objects: Objects, args: _DeviceLine) -> None:
    members = objects["device"].members
    enums = objects["device"].enums
    if args.type in enums:
        raise ValueError(f"Device type {args.type!r} is already sealed")
    elif args.define:
        members[args.type] = []
        objects["device"].sorts[args.type] = args.sort
    elif args.only:
        members[args.type] = [DeviceRow(args.id, args.target, args.room, args.name or args.id)] if args.id else []
        objects["device"].sorts[args.type] = args.sort
        enums[args.type] = _build_enum(objects, args.type, zigbee_config)
    elif args.type not in members:
        raise ValueError(f"Unknown device type {args.type!r}: expected one of {list(members)}")
    elif args.seal:
        enums[args.type] = _build_enum(objects, args.type, zigbee_config)
    else:
        members[args.type].append(DeviceRow(args.id, args.target, args.room, args.name or args.id))


def _version(objects: Objects, args: _VersionLine) -> None:
    if "number" in objects["version"]:
        raise ValueError("Config version is already set")
    if args.number != CONFIG_VERSION:
        raise ValueError(f"Unsupported config version {args.number}: this orc reads version {CONFIG_VERSION}")
    objects["version"]["number"] = args.number


def _named_command(objects: Objects, args: _CommandLine) -> None:
    named = objects["command"]
    if args.define:
        if not re.fullmatch(r"\w+", args.name):
            raise ValueError(f"Invalid command name {args.name!r}: expected letters, digits and underscores")
        elif args.name in named:
            raise ValueError(f"Command {args.name!r} is already defined")
        named[args.name] = ()
    elif args.name not in named:
        raise ValueError(f"Unknown command {args.name!r}: expected one of {tuple(named)}")
    else:
        named[args.name] = (*named[args.name], _command(objects, args.devices, args.state))


def _include(objects: Objects, spec: str) -> m.Commands:
    if (match := _INCLUDE.fullmatch(spec.strip())) is None:
        raise ValueError(f"Invalid include {spec!r}: expected NAME or NAME - <devices>")
    name, minus = match.groups()
    named = objects["command"]
    if (commands := named.get(name)) is None:
        raise ValueError(f"Unknown command {name!r}: expected one of {tuple(named)}")
    if minus:
        removed = set(cast.resolve_device(minus, objects["device"].enums).all())
        kept = [(command, tuple(d for d in command.subject.all() if d not in removed)) for command in commands]
        commands = tuple(replace(command, subject=m.Devices(members)) for command, members in kept if members)
    if not commands:
        raise ValueError(f"Include {spec!r} leaves no commands")
    return commands


def _room(objects: Objects, args: _RoomLine) -> None:
    rooms = objects["room"]
    base = rooms.get(args.name, em.Action())
    command = _command(objects, args.devices, args.state)
    if others := sorted({d.kind for d in command.subject.all() if d.kind != "Light"}):
        raise ValueError(f"Room {args.name!r} takes only Light devices, got {others} in {args.devices!r}")
    rooms[args.name] = replace(base, commands=(*base.commands, command))


def _ad_hoc(objects: Objects, args: _AdHocLine) -> None:
    ad_hoc_routines = objects["ad_hoc"]
    if args.define:
        if args.id in ad_hoc_routines:
            raise ValueError(f"Ad-hoc routine {args.id!r} is already defined")
        config = m.AdhocAction(
            name=args.name,
            snapshot=timedelta(minutes=args.snapshot) if args.snapshot is not None else None,
            delay=timedelta(minutes=args.delay) if args.delay is not None else timedelta(),
            section=cast.section(args.section),
            reset=not args.no_reset,
        )
    elif args.id in ad_hoc_routines:
        config = ad_hoc_routines[args.id]
    else:
        raise ValueError(f"Unknown ad-hoc routine {args.id!r}: expected one of {tuple(ad_hoc_routines)}")
    if args.include:
        config = replace(config, commands=(*config.commands, *_include(objects, args.command)))
    elif args.devices is not None and args.state is not None:
        config = replace(config, commands=(*config.commands, _command(objects, args.devices, args.state)))
    ad_hoc_routines[args.id] = config


def _remote(objects: Objects, args: _RemoteLine) -> None:
    if args.event not in m.ButtonEvent:
        raise ValueError(f"Invalid button event {args.event!r}: expected one of {sorted(m.ButtonEvent)}")
    objects["remote"] = (*objects["remote"], m.Remote(cast_device(args.device, objects), args.button, args.event, args.action))


def _group(objects: Objects, args: _GroupLine) -> None:
    objects["group"] = (*objects["group"], m.ButtonGroup(args.id, args.title))


def _button(objects: Objects, args: _ButtonLine) -> None:
    if (args.stripe_from is None) != (args.stripe_to is None):
        raise ValueError(f"Button {args.id!r} needs both --stripe-from and --stripe-to, or neither")
    objects["button"] = (*objects["button"], m.SceneButton(args.id, args.group, args.stripe_from, args.stripe_to))


def _plugin(objects: Objects, args: _PluginLine) -> None:
    section, icon = cast.section(args.section), m.Plugin.icon if args.icon is None else args.icon
    if args.function:
        func = typing.cast("m.PluginFunc", engine_cast.resolve_function(f"{args.module.__name__}.{args.function}"))
        objects["plugin"].append(
            m.CallablePlugin(name=args.name, module=args.module, func=func, section=section or m.CallablePlugin.section, icon=icon)
        )
    else:
        objects["plugin"].append(m.Plugin(name=args.name, module=args.module, section=section, icon=icon))


def _provider(objects: Objects, args: _ProviderLine) -> None:
    objects["provider"].setdefault(args.owner, {})[args.service] = args.module


def _routine(objects: Objects, args: _RoutineLine) -> None:
    routines = objects["routine"]
    if args.define:
        if args.id in routines:
            raise ValueError(f"Routine {args.id!r} is already defined")
        tags = frozenset({m.SKIP_REPLAY_TAG}) if args.skip_replay else frozenset()
        routines[args.id] = em.Rule((), name=args.name, tags=tags)
    elif (routine := routines.get(args.id)) is None:
        raise ValueError(f"Unknown routine {args.id!r}: expected one of {tuple(routines)}")
    else:
        condition = _condition(objects, args)
        if args.include:
            steps = tuple(em.Step(condition, replace(command, tag=condition)) for command in _include(objects, args.command))
        else:
            steps = (em.Step(condition, _command(objects, args.devices, args.state, condition)),)
        routines[args.id] = replace(routine, steps=(*routine.steps, *steps))


def _theme(objects: Objects, args: _ThemeLine) -> None:
    if (rule := objects["routine"].get(args.routine)) is None:
        raise ValueError(f"Unknown routine {args.routine!r}: expected one of {tuple(objects['routine'])}")
    theme = objects["theme"].setdefault(args.name, m.Theme(args.name))
    theme.entries = (*theme.entries, m.ThemeEntry(args.time, rule, args.routine))
