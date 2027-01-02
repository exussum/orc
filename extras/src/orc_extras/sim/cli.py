"""``orc-sim STATE [CONFIG]``: prints what a config's rules do in a pretend house. orc's README describes the state file."""

import argparse
import os
import sys
from collections import namedtuple
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from command_cfg import array, load
from more_itertools import split_at
from orc_engine import model as em

from orc import api, config
from orc import model as m
from orc.dal.hub import hubitat
from orc.kernel import cast
from orc.kernel.loader import ac_state
from orc_extras.sim.simulator import CLOSED, INACTIVE, Attribute, Event, Push, Simulator, simulator, status
from orc_extras.sim.simulator import Set as Sent

_GRAMMAR = """
weather <condition> <temperature>
set <device> <value>
set <device> <attribute> <value>
start <date> <time>
wait <duration>
run <routine>
check <device> <value>
check <device> <attribute> <value>
"""
_SECONDS = {"s": 1, "m": 60, "h": 3600}

Weather = namedtuple("Weather", "condition temperature")
Set = namedtuple("Set", "device value attribute")
Start = namedtuple("Start", "now")
Wait = namedtuple("Wait", "seconds")
Run = namedtuple("Run", "routine")
Check = namedtuple("Check", "device value attribute")


@dataclass(frozen=True)
class Checked(Event):
    what: str
    wrong: str


class Parse:
    def __init__(self, text: str) -> None:
        self.lines: list[Any] = []
        commands = {
            "weather": array(self.weather),
            "set": array(self.set),
            "start": array(self.start),
            "wait": array(self.wait),
            "run": array(self.run),
            "check": array(self.check),
        }
        load(text, _GRAMMAR, commands, define="let")

    def weather(self, condition: str, temperature: str) -> None:
        self.lines.append(Weather(m.WeatherCondition(condition.upper()), float(temperature)))

    def set(self, device: str, value: str, attribute: str | None = None) -> None:
        self.lines.append(Set(device, value, attribute))

    def start(self, date: str, time: str) -> None:
        if self._started():
            raise ValueError("only one start line is allowed")
        self.lines.append(Start(datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M%z")))

    def wait(self, duration: str) -> None:
        if duration[-1] not in _SECONDS:
            raise ValueError(f"wait takes s, m or h, such as 10m, not {duration!r}")
        self.lines.append(Wait(int(duration[:-1]) * _SECONDS[duration[-1]]))

    def run(self, routine: str) -> None:
        self.lines.append(Run(routine))

    def check(self, device: str, value: str, attribute: str | None = None) -> None:
        if not self._started():
            raise ValueError("check goes below start")
        self.lines.append(Check(device, value, attribute))

    def _started(self) -> bool:
        return any(isinstance(line, Start) for line in self.lines)


def play(lines: list[Any], config_dir: Path) -> list[Event]:
    """What orc told each device and phone, and how each check came out."""
    before, (start,), after = split_at(lines, lambda line: isinstance(line, Start), keep_separator=True)
    with simulator(config_dir, start.now) as house:
        for sensor in config.devices.Sensor:  # a config does not say which kind each one is
            house.do(status(sensor, Attribute.MOTION, INACTIVE))
            house.do(status(sensor, Attribute.CONTACT, CLOSED))
        for line in before:
            _do(house, line)
        house.start()
        for line in after:
            _do(house, line)
            house.run_ready_jobs()
        return house.events(Sent, Push, Checked)


def _do(house: Simulator, line: Any) -> None:
    match line:
        case Weather(condition, temperature):
            config.providers.weather.set_weather(condition, temperature)
        case Set(person, "home"):
            house.arrive(person.removeprefix("Presence."))
        case Set(person, "away"):
            house.leave(person.removeprefix("Presence."))
        case Set(device, value, None):
            found = _devices(device)
            house.do(em.Command(found, _state(found, value)))
        case Set(device, value, attribute):
            house.do(status(_devices(device).one(), attribute, value))
        case Wait(seconds):
            house.wait(seconds=seconds)
        case Run(routine):
            house.press_routine(routine)
        case Check(device, value, attribute):
            what = " ".join(word for word in (device, attribute, value) if word)
            wrong = ", ".join(now for same, now in _compare(line) if not same)
            house.history.append(Checked(f"{api.local_now():%H:%M}", what, wrong))


def _compare(check: Check) -> Iterator[tuple[bool, str]]:
    """Whether each thing is as expected, and how it is now."""
    match check:
        case Check(person, "home" | "away" as where):
            name, home = person.removeprefix("Presence."), api.present_names()
            now = {each.name: "home" if each.name in home else "away" for each in config.people}[name]
            yield now == where, f"{name} is {now}"
        case Check(name, value, None):
            found = _devices(name)
            for device in found.all():
                same, now = _compare_device(device, _state(found, value))
                yield same, f"{device.name} is {now}"
        case Check(name, value, attribute):
            device = _devices(name).one()
            state = api.device_state(str(device.value))
            reading = state.attributes.get(attribute) if state else None
            yield str(reading) == value, f"{device.name} {attribute} is {reading}"


def _compare_device(device: m.DeviceEnum, expected: Any) -> tuple[bool, str]:
    match device.kind:
        case "Light":
            light: Any = hubitat.current_light(device.value)
            color = f"hue:{light.hue}:{light.saturation}" if light.color_mode == m.ColorMode.RGB else f"ct:{light.color_temperature}"
            now = m.OFF if light.switch == m.OFF else f"{light.level} {color}"
            return m.fuzzy_eq(hubitat.light_state(device, expected), light), now
        case "AC":
            ac = api.ac_state(device)
            return m.fuzzy_eq(expected, ac), str(ac)
        case "Chromecast":
            sound = config.providers.chromecast.fetch_state(device)
            return expected in (sound.playback, sound.volume), f"{sound.playback} at {sound.volume}"
        case "USB":
            volume = config.providers.audio.fetch_state(device).volume
            return expected == volume, str(volume)
    raise ValueError(f"check does not work for {device.kind} devices")


def _devices(name: str) -> m.Devices:
    return cast.resolve_device(name, dict(config.devices.items()))


def _state(devices: m.Devices, value: str) -> Any:
    if value in m.Playback:
        return m.Playback(value)
    return ac_state(devices.all(), cast.state(value), dict(config.devices.items()), source=value)


def _text(event: Event) -> str:
    match event:
        case Sent(when, device, value):
            return f"{when}  {device} {value}"
        case Push(when, _, body):
            return f"{when}  Push {body}"
        case Checked(when, what, wrong):
            return f"{when}  check {what}: {f'FAILED, {wrong}' if wrong else 'ok'}"
    raise TypeError(event)


def main() -> None:
    parser = argparse.ArgumentParser(prog="orc-sim", description="Print what a config's rules do in a pretend house.")
    parser.add_argument("state", type=Path, help="a file saying how the house is, when orc starts, and what happens then")
    parser.add_argument("config", type=Path, nargs="?", default=os.getenv("ORC_CONFIG_DIR", "src"), help="the folder with config.ccfg")
    args = parser.parse_args()
    events = play(Parse(args.state.read_text()).lines, args.config)
    for event in events:
        print(_text(event))
    sys.exit(1 if any(isinstance(event, Checked) and event.wrong for event in events) else 0)
