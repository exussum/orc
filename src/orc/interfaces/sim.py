"""``orc-sim STATE [--config DIR]``: what a config's rules would do, on a pretend house. The state file says how the house is,
then what happens in it, in the config's own language; what orc does at once is printed, then the jobs it leaves queued.
README.md describes the file."""

import argparse
import os
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import command_cfg
import time_machine
from command_cfg import ConfigError, array
from orc_engine import model as em
from orc_queue import AnyJob

from orc import api, config
from orc import model as m
from orc.kernel import cast
from orc.kernel.loader import ac_state
from orc.simulation import ACTIVE, CLOSED, INACTIVE, OPEN, Attribute, Simulation, load_config, plugin_stubs, status

GRAMMAR = """
at <date> <time>
weather <condition> <temperature>
home <person>
theme <name>

now set <devices> <state>
now says <device> <attribute> <value>

then set <devices> <state>
then says <device> <attribute> <value>
then run <routine>
"""


class _File(NamedTuple):
    """A state file, read: the words are now orc's own objects."""

    at: datetime
    weather: m.WeatherCondition
    temperature: float
    home: list[str]
    theme: str | None
    now: list[Any]  # what ``Simulation.do`` takes, before orc starts
    then: list[Any]  # and after


def main() -> None:
    parser = argparse.ArgumentParser(prog="orc-sim", description="Show what a config's rules would do, on a pretend house.")
    parser.add_argument("state", type=Path, help="a file saying how the house is, then what happens in it")
    parser.add_argument("--config", default=os.getenv("ORC_CONFIG_DIR", "src"), metavar="DIR", help="the folder with config.ccfg")
    args = parser.parse_args()
    os.environ.update(ORC_CONFIG_DIR=args.config, ORC_QUIET_STUBS="1")
    sys.addaudithook(_block_network)
    try:
        with tempfile.TemporaryDirectory() as folder:
            load_config()
            config.settings = config.settings._replace(jobs_db=f"{folder}/jobs.sqlite", media_dir=folder)
            with _errors_at(str(args.state)):
                file = _read(args.state.read_text())
            with time_machine.travel(file.at, tick=False) as clock:
                _run(Simulation(clock), file)
    except OSError as exc:
        sys.exit(f"{exc.filename}: {(exc.strerror or str(exc)).lower()}")
    except ConfigError as exc:
        sys.exit(str(exc))


def _block_network(event: str, args: tuple[Any, ...]) -> None:
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto", "socket.sendmsg"):
        raise RuntimeError(f"orc-sim opens no connections, but something tried to: {event} {args[1:]}")


def _run(house: Simulation, file: _File) -> None:
    with _errors_at("start"):
        _start(house, file)
    for number, event in enumerate(file.then, 1):
        with _errors_at(f"step {number}"):
            house.do(event)
            house.run_ready_jobs()
    _print(house, file.at)


def _start(house: Simulation, file: _File) -> None:
    config.providers.weather.set_weather(file.weather, file.temperature)
    for event in file.now:
        house.do(event)
    house.start(file.home)
    if file.theme:
        api.set_theme_override(file.theme, file.at.date(), file.at.date())
        api.rebuild_iot_schedule()
    house.run_ready_jobs()


def _read(text: str) -> _File:
    """Checks the whole file, before anything runs."""
    lines = command_cfg.load(
        text,
        GRAMMAR,
        {
            "at": array(_at),
            "weather": array(_weather),
            "home": array(_person),
            "theme": array(_theme),
            "now": array(_event),
            "then": array(_event),
        },
    )
    at, (weather, temperature) = _only("at", lines), _only("weather", lines)
    theme = _only("theme", lines) if lines["theme"] else None
    if missing := _unsaid(lines["now"]):
        raise ValueError(f"a now line is required for {', '.join(missing)}")
    return _File(at, weather, temperature, lines["home"], theme, lines["now"], lines["then"])


def _only(command: str, lines: dict[str, list[Any]]) -> Any:
    if (count := len(lines[command])) != 1:
        raise ValueError(f"one {command} line is required, got {count}")
    return lines[command][0]


def _unsaid(now: list[Any]) -> list[str]:
    """The sensors and ACs the file does not mention. A light left out is off."""
    said = set()
    for event in now:
        match event:
            case m.Status(device=device):
                said.add(f"{device.source}.{device.name}")
            case em.Command(subject=devices):
                said.update(f"{device.kind}.{device.name}" for device in devices.all())
    required = [f"{device.kind}.{device.name}" for device in (*config.devices.Sensor, *config.devices.AC)]
    return [name for name in required if name not in said]


def _at(date: str, time: str) -> datetime:
    return datetime.fromisoformat(f"{date} {time}").replace(tzinfo=config.settings.tz)


def _weather(condition: str, temperature: str) -> tuple[m.WeatherCondition, float]:
    return _look_up(condition, {each.lower(): each for each in m.WeatherCondition}), float(temperature)


def _person(person: str) -> str:
    return _look_up(person, {each.name: each for each in config.people}).name


def _theme(name: str) -> str:
    return _look_up(name, config.themes).name


def _event(**line: Any) -> Any:
    """What ``Simulation.do`` takes, from a now or then line."""
    match line:
        case {"set": True, "devices": devices, "state": state}:
            return _command(cast.resolve_device(devices, vars(config.devices)), state)
        case {"says": True, "device": device, "attribute": attribute, "value": value}:
            return _reading(cast.resolve_device(device, vars(config.devices)).one(), attribute, value)
        case {"routine": name}:
            return _look_up(name, config.ad_hoc_routines | config.schedule_routines)


def _command(devices: m.Devices, text: str) -> m.DeviceCommand:
    state = m.Playback(text) if text in m.Playback else cast.state(text)
    state = ac_state(devices.all(), state, {"AC": config.devices.AC}, source=text)
    for device in devices.all():
        if not isinstance(state, _look_up(device.kind, _SETS)):
            raise ValueError(f"{device.kind}.{device.name} cannot be set to {text}")
    if isinstance(state, int) and state > 100:
        raise ValueError(f"{state} is over 100")
    return em.Command(devices, state)


def _reading(device: m.DeviceEnum, attribute: str, text: str) -> m.Status:
    match _look_up(attribute, _look_up(device.kind, _says())):
        case type() as value_type:
            return status(device, attribute, value_type(text))
        case words:
            return status(device, attribute, _look_up(text, {str(word): word for word in words}))


def _look_up(name: str, table: Mapping[str, Any]) -> Any:
    if name not in table:
        raise ValueError(f"{name!r} is not one of {', '.join(sorted(table))}")
    return table[name]


_SETS: dict[str, Any] = {  # what someone can set by hand, and to what
    "Light": (str, int, m.LightState),
    "AC": m.AcState,
    "Chromecast": (int, m.Playback),
    "USB": int,
}


@cache
def _says() -> dict[str, dict[str, Any]]:
    """What reports something, and what it can say: the value's type, or the words it can be. A plugin's stub lists its own."""
    return {
        "Sensor": {
            Attribute.CONTACT: (OPEN, CLOSED),
            Attribute.MOTION: (ACTIVE, INACTIVE),
            Attribute.TEMPERATURE: float,
            Attribute.HUMIDITY: float,
            Attribute.BATTERY: int,
        },
        "Button": {**dict.fromkeys(m.ButtonEvent, int), Attribute.BATTERY: int},
        **{kind: stub.SENSORS[kind] for kind, stub in plugin_stubs("SENSORS").items()},
    }


def _print(house: Simulation, now: datetime) -> None:
    lines = [_line(each) for each in house.history] + [("queued", _job(job, now)) for job in house.waiting()]
    for label, text in lines or [("nothing happened", "")]:
        print(f"{label:6} {text}".rstrip())


def _line(each: m.DeviceCommand | m.Line) -> tuple[str, str]:
    if isinstance(each, m.Line):
        return "log", each.text.plain()
    device, value = each.subject.one(), each.value
    prefix = "ac:" if isinstance(value, m.AcState) and value.mode else ""  # as a config has it
    return "set", f"{device.kind}.{device.name} {prefix}{value}"


def _job(job: AnyJob[Any], now: datetime) -> str:
    due = job.run_at.astimezone(now.tzinfo)
    return f"{due:%H:%M} {job.name}" if due.date() == now.date() else f"{due:%Y-%m-%d %H:%M} {job.name}"


@contextmanager
def _errors_at(where: str) -> Iterator[None]:
    """Says where a mistake is. Any other error is a bug in orc, so it keeps its traceback."""
    try:
        yield
    except (ConfigError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"{where}: {exc}") from exc
