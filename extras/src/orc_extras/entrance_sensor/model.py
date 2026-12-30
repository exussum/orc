from dataclasses import dataclass
from datetime import time
from typing import NamedTuple

from orc.model import Commands, DeviceEnum, Routine


class Settings(NamedTuple):
    cleanup_delay_minutes: int
    entrance: DeviceEnum
    patio_door: DeviceEnum
    active_event: str
    inactive_event: str
    snapshot: int
    listener: str


class Messages(NamedTuple):
    log_present: str
    log_door_open: str
    log_absent: str
    log_shutdown: str
    log_nobody: str


class Rules(NamedTuple):
    inside: str
    present: str
    absent: str
    shutdown: str


class Timed(NamedTuple):
    start: time
    stop: time
    commands: Commands


@dataclass
class Sensor:
    setting: Settings
    message: Messages
    rules: Rules
    timed: tuple[Routine, ...]
