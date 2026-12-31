import hashlib
from datetime import timedelta
from itertools import starmap

import orc_extras.gmail_sorter
from orc import model as m
from orc.log import ActiveTrigger
from orc.plugins import state_of
from orc_extras.gmail_sorter import api
from orc_extras.gmail_sorter.model import Account, Log, Notice, State

FAILED = "Failed: {exc}"
UNREAD = "{name}: {count} unread"

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(_run_cycle, crontab, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def _run_cycle(payload: None, *, ctx: m.AppContext) -> None:
    state = state_of(ctx, orc_extras.gmail_sorter, State)
    cutoff = ctx.api.local_now() - timedelta(days=state.settings.archive_after_days)
    for account in state.accounts:
        ActiveTrigger.set(m.Trigger(account.name, log_source=Log.GMAIL))
        try:
            unread = api.cycle(
                account.address,
                ctx.config.secrets.other[account.password_secret],
                [rule for rule in state.rules if rule.account == account.name],
                [line for line in state.classify if line.account == account.name],
                cutoff,
                state.settings.http_timeout,
            )
        except Exception as exc:
            ctx.log.write(m.Text(FAILED, exc=exc))
            continue
        _notify_unread(ctx, account, unread)


def _store_notified(ctx: m.AppContext, notified: dict[str, str]) -> None:
    with ctx.plugin_state as states:
        states[orc_extras.gmail_sorter] = state_of(ctx, orc_extras.gmail_sorter, State)._replace(
            notified=tuple(starmap(Notice, notified.items()))
        )


def _digest(unread: set[str]) -> str:
    return hashlib.md5("\n".join(sorted(unread)).encode(), usedforsecurity=False).hexdigest()


def _notify_unread(ctx: m.AppContext, account: Account, unread: set[str]) -> None:
    notified = dict(state_of(ctx, orc_extras.gmail_sorter, State).notified)
    if not unread:
        notified.pop(account.address, None)
        _store_notified(ctx, notified)
        return
    digest = _digest(unread)
    if notified.get(account.address) == digest:
        return
    _store_notified(ctx, notified | {account.address: digest})
    ctx.api.notify(
        m.Text(UNREAD, name=account.name, count=len(unread)),
        m.Notification(("gmail-unread", account.name), f"https://mail.google.com/mail/?authuser={account.address}"),
    )
