from collections.abc import Callable
from datetime import datetime
from typing import Any

from orc import model as m
from orc.dal import warn_stub

REQUIRED_SECRETS: dict[str, Callable[[str], Any]] = {}

warn_stub("weather")

_condition = m.WeatherCondition.SUNNY
_temperature = 70.0


def set_weather(condition: m.WeatherCondition, temperature: float) -> None:
    global _condition, _temperature
    _condition, _temperature = condition, temperature


def reset() -> None:
    set_weather(m.WeatherCondition.SUNNY, 70.0)


def fetch_weather(now: datetime, lat: float, lon: float) -> frozenset[m.WeatherCondition]:
    return frozenset({_condition})


def fetch_temperature(now: datetime, lat: float, lon: float) -> float:
    return _temperature
