from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import cast

import icalendar
import recurring_ical_events
import requests

from orc_extras.calendar.dal.interfaces import Meeting

_CALENDAR: type[icalendar.Calendar] = icalendar.Calendar


def fetch_ical(start: datetime, end: datetime | timedelta, url: str, timeout: int) -> Iterator[Meeting]:
    ical_string = requests.get(url, timeout=timeout).content
    a_calendar = _CALENDAR.from_ical(ical_string)
    for event in recurring_ical_events.of(a_calendar).between(start, end):
        begins = event.start
        if not isinstance(begins, datetime):
            continue
        if begins.tzinfo is None:
            begins, ends = begins.replace(tzinfo=start.tzinfo), cast("datetime", event.end)
            event.start, event.end = begins, ends.replace(tzinfo=start.tzinfo)
        if begins >= start:
            yield cast("Meeting", event)
