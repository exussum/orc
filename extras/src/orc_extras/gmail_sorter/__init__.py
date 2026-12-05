from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from command_cfg import array, scalar
from orc_engine import cast

from orc.kernel.loader import load_plugin_config
from orc.model import AppContext
from orc_extras.gmail_sorter import plugins, sqlite
from orc_extras.gmail_sorter.api import Classify, Rule

CONFIG = "orc_extras/gmail_sorter"
GRAMMAR = """
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
classify <account> <label>
"""


class Settings(NamedTuple):
    cron: str
    archive_after_days: int


class Account(NamedTuple):
    name: str
    address: str
    password_secret: str


SERIALIZERS = {
    "setting": scalar(Settings, types={"archive_after_days": cast.int}),
    "account": array(Account),
    "rule": array(Rule),
    "classify": array(Classify),
}


def load_settings(config: Any) -> Settings:
    return load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS).setting


def load(config: Any) -> tuple[list[Account], list[Rule], list[Classify]]:
    parsed = load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS)
    accounts, rules, classify = list(parsed.account), list(parsed.rule), list(parsed.classify)
    names = {account.name for account in accounts}
    for line in [*rules, *classify]:
        if line.account not in names:
            raise ValueError(f"Unknown account {line.account!r}: expected one of {sorted(names)}")
    return accounts, rules, classify


def secret_checks(accounts: list[Account]) -> dict[str, Callable[[str], Any]]:
    return {account.password_secret: cast.nonblank for account in accounts}


def declare(declarations: Any) -> None:
    accounts, _, _ = load(declarations)
    declarations.declare(setup=[setup], secrets=secret_checks(accounts), scripts=[Path(__file__).parent / "static" / "gmail_sorter.js"])


def setup(ctx: AppContext) -> None:
    sqlite.init_db()
    plugins.schedule_cron(ctx, load_settings(ctx.config).cron)
