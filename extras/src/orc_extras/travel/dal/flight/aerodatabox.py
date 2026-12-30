from datetime import datetime, timedelta
from typing import NotRequired, TypedDict

import requests
from yarl import URL

_HOST = "aerodatabox.p.rapidapi.com"


class _Time(TypedDict):
    utc: str


class _Airport(TypedDict):
    name: str
    iata: NotRequired[str]


class _Arrival(TypedDict):
    airport: _Airport
    scheduledTime: _Time
    predictedTime: NotRequired[_Time]
    revisedTime: NotRequired[_Time]
    terminal: NotRequired[str]


class _Flight(TypedDict):
    arrival: _Arrival


def arrival(key: str, iata: str, when: datetime, airport: str | None, timeout: int) -> tuple[datetime, str, str | None]:
    response = requests.get(
        str(URL.build(scheme="https", host=_HOST) / "flights/number" / iata / when.date().isoformat()),
        params={"dateLocalRole": "Both"},
        headers={"x-rapidapi-key": key, "x-rapidapi-host": _HOST},
        timeout=timeout,
    )
    response.raise_for_status()
    flights: list[_Flight] = response.json()
    arrivals = [f["arrival"] for f in flights if airport is None or f["arrival"]["airport"].get("iata") == airport]
    if not arrivals:
        raise LookupError(f"no {iata} arrival at {airport or 'any airport'} on {when.date()}")

    def gap(point: _Arrival) -> timedelta:
        return abs(_time(point) - when)

    a = min(arrivals, key=gap)
    return _time(a), a["airport"]["name"], a.get("terminal")


def _time(point: _Arrival) -> datetime:
    t = point.get("revisedTime") or point.get("predictedTime") or point["scheduledTime"]
    return datetime.fromisoformat(t["utc"].replace(" ", "T"))
