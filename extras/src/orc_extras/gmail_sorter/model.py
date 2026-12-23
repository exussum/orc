from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import NamedTuple

from orc import model as m


class Rule(NamedTuple):
    """`rule <account> <sender> <label>`: a sender glob that files mail under a label."""

    account: str
    sender: str
    label: str

    def matches(self, address: str) -> bool:
        return fnmatchcase(address.casefold(), self.sender.casefold())


class Classify(NamedTuple):
    """`classify <account> <label>`: a label the classifier may file mail under."""

    account: str
    label: str


class Log(m.LogSourceEnum):
    GMAIL = "gmail"


class Settings(NamedTuple):
    cron: str
    archive_after_days: int
    http_timeout: int


class Account(NamedTuple):
    name: str
    address: str
    password_secret: str


@dataclass
class State:
    settings: Settings
    accounts: list[Account]
    rules: list[Rule]
    classify: list[Classify]
    # Per address, archived UIDs whose sender was checked; config only changes on restart, so they stay checked.
    scanned: dict[str, set[str]] = field(default_factory=dict)
    # Per address, hash of the unread set last notified; cleared when no mail is unread. Lost on restart, so one repeat then.
    notified: dict[str, str] = field(default_factory=dict)
