from datetime import date
from typing import TypedDict

import requests

import orc
from orc.decorators import cached_last


class _Holiday(TypedDict):
    date: str
    exchange: str
    status: str


def market_holiday(today: date) -> bool:
    return any(
        e["date"] == today.strftime("%Y-%m-%d") and e["exchange"] == "NYSE" and e["status"] == "closed" for e in _fetch_holidays(today.year)
    )


@cached_last(2)
def _fetch_holidays(year: int) -> list[_Holiday]:
    response = requests.get(orc.config.secrets.market_holidays_url, timeout=orc.config.settings.http_timeout)
    response.raise_for_status()
    result: list[_Holiday] | dict[str, str] = response.json()
    if isinstance(result, dict):
        raise RuntimeError(result.get("error", result))
    return result
