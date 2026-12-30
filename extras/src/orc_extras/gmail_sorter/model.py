from fnmatch import fnmatchcase
from typing import NamedTuple

from orc import model as m


class Rule(NamedTuple):
    account: str
    sender: str
    label: str

    def matches(self, address: str) -> bool:
        return fnmatchcase(address.casefold(), self.sender.casefold())


class Classify(NamedTuple):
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


class State(NamedTuple):
    settings: Settings
    accounts: tuple[Account, ...]
    rules: tuple[Rule, ...]
    classify: tuple[Classify, ...]
    scanned: tuple[tuple[str, frozenset[str]], ...] = ()  # address, archived mail already looked at
    notified: tuple[tuple[str, str], ...] = ()  # address, digest of the unread mail it was last told about
