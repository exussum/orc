from collections.abc import Callable
from typing import NamedTuple

from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.gmail_sorter import api

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"
CRONTAB = "*/15 * * * *"


class Log(m.LogSourceEnum):
    GMAIL_SORTER = "gmail_sorter"


class Login(NamedTuple):
    """A configured account with its secrets resolved; what the IMAP calls take."""

    name: str
    address: str
    password: str


def schedule_cron(ctx: m.AppContext) -> None:
    ctx.scheduler.cron(_run_cycle, CRONTAB, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def _run_cycle(*, ctx: m.AppContext) -> None:
    # Imported here: the package __init__ imports this module, so a top-level import would be circular.
    from orc_extras.gmail_sorter import load

    accounts, rules = load(ctx.config)
    secrets = ctx.config.secrets.other
    for account in accounts:
        login = Login(account.name, account.address, secrets[account.password_secret])
        account_rules = [rule for rule in rules if rule.account == account.name]
        unread = api.cycle(login, account_rules, _report(ctx, login))
        _notify_unread(ctx, login, unread)


def _report(ctx: m.AppContext, login: Login) -> Callable[[str], None]:
    def report(line: str) -> None:
        ActiveTrigger.set(m.Integration(login.name, log_source=Log.GMAIL_SORTER))
        ctx.log.write(line)

    return report


def _notify_unread(ctx: m.AppContext, login: Login, unread: int) -> None:
    """One push per account, tagged so each cycle replaces the last instead of stacking. No log row."""
    ActiveTrigger.set(m.Integration(login.name, log_source=Log.GMAIL_SORTER))
    ctx.api.notify(f"{unread} unread", m.Notification(("gmail-unread", login.name), "/log/"))
