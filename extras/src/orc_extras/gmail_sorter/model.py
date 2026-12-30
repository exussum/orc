from dataclasses import dataclass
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


@dataclass
class Config:
    settings: Settings
    accounts: list[Account]
    rules: list[Rule]
    classify: list[Classify]
