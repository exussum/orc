from collections.abc import Callable
from typing import Any, NamedTuple

from command_cfg import array, scalar
from orc_engine import cast

from orc.kernel.loader import load_plugin_config
from orc.model import AppContext
from orc_extras.gmail_sorter import plugins
from orc_extras.gmail_sorter.api import Rule

CONFIG = "orc_extras/gmail_sorter"
GRAMMAR = """
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
"""


class Settings(NamedTuple):
    cron: str
    wait_days: int


class Account(NamedTuple):
    name: str
    address: str
    password_secret: str


SERIALIZERS = {
    "setting": scalar(Settings, types={"wait_days": cast.int}),
    "account": array(Account),
    "rule": array(Rule),
}


def load_settings(config: Any) -> Settings:
    return load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS).setting


def load(config: Any) -> tuple[list[Account], list[Rule]]:
    parsed = load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS)
    accounts, rules = list(parsed.account), list(parsed.rule)
    names = {account.name for account in accounts}
    for rule in rules:
        if rule.account not in names:
            raise ValueError(f"Unknown account {rule.account!r}: expected one of {sorted(names)}")
    return accounts, rules


def secret_checks(accounts: list[Account]) -> dict[str, Callable[[str], Any]]:
    return {account.password_secret: cast.nonblank for account in accounts}


def declare(declarations: Any) -> None:
    accounts, _ = load(declarations)
    declarations.declare(setup=[setup], secrets=secret_checks(accounts))


def setup(ctx: AppContext) -> None:
    plugins.schedule_cron(ctx, load_settings(ctx.config).cron)
