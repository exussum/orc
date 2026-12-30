from datetime import datetime
from typing import NamedTuple, TypedDict

import requests

import orc
from orc import model as m
from orc.decorators import cached_last

_SUNNY_CODES: set[int] = {0, 1}  # WMO 0=clear sky, 1=mainly clear


_REQUEST_FAILED: type[Exception] = requests.RequestException


class _Hourly(TypedDict):
    weather_code: list[int]
    temperature_2m: list[float]


class _Forecast(TypedDict):
    hourly: _Hourly


class Hour(NamedTuple):
    code: int
    temperature: float


def fetch_weather(now: datetime, lat: float, lon: float) -> frozenset[m.WeatherCondition]:
    try:
        code = _hour_forecast(now, lat, lon).code
    except _REQUEST_FAILED:
        return frozenset()
    return frozenset({m.WeatherCondition.SUNNY if code in _SUNNY_CODES else m.WeatherCondition.CLOUDY})


def fetch_temperature(now: datetime, lat: float, lon: float) -> float | None:
    try:
        return _hour_forecast(now, lat, lon).temperature
    except _REQUEST_FAILED:
        return None


def _hour_forecast(when: datetime, lat: float, lon: float) -> Hour:
    fetched = datetime.now(orc.config.settings.tz).replace(minute=0, second=0, microsecond=0)
    return _forecast(when.replace(minute=0, second=0, microsecond=0), fetched, lat, lon)


@cached_last(10)
def _forecast(now: datetime, fetched: datetime, lat: float, lon: float) -> Hour:
    date_str = now.strftime("%Y-%m-%d")
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": str(lat),
            "longitude": str(lon),
            "hourly": "weather_code,temperature_2m",
            "temperature_unit": "fahrenheit",
            "start_date": date_str,
            "end_date": date_str,
            "timezone": str(orc.config.settings.tz),
        },
        timeout=orc.config.settings.http_timeout,
    )
    response.raise_for_status()
    forecast: _Forecast = response.json()
    hourly = forecast["hourly"]
    return Hour(hourly["weather_code"][now.hour], hourly["temperature_2m"][now.hour])
