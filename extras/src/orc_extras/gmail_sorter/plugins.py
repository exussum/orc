import hashlib
from datetime import timedelta
from itertools import starmap
from typing import Any

from orc_engine import cast

import orc_extras.gmail_sorter
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.gmail_sorter import api
from orc_extras.gmail_sorter.model import Account, Log, Notice, Scan, State

FAILED = "Failed: {exc}"
UNREAD = "{name}: {count} unread"

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(_run_cycle, crontab, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def _run_cycle(payload: None, *, ctx: m.AppContext) -> None:
    state = _state(ctx)
    cutoff = ctx.api.local_now() - timedelta(days=state.settings.archive_after_days)
    for account in state.accounts:
        ActiveTrigger.set(m.Trigger(account.name, log_source=Log.GMAIL))
        scanned = set(dict(state.scanned).get(account.address, ()))
        try:
            unread = api.cycle(
                account.address,
                ctx.config.secrets.other[account.password_secret],
                [rule for rule in state.rules if rule.account == account.name],
                [line for line in state.classify if line.account == account.name],
                cutoff,
                scanned,
                state.settings.http_timeout,
            )
        except Exception as exc:
            ctx.log.write(m.Text(FAILED, exc=exc))
            continue
        finally:
            scans = dict(_state(ctx).scanned) | {account.address: frozenset(scanned)}
            _update(ctx, scanned=tuple(starmap(Scan, scans.items())))
        _notify_unread(ctx, account, unread)


def _state(ctx: m.AppContext) -> State:
    return cast.instance(ctx.plugin_state[orc_extras.gmail_sorter], State)


def _update(ctx: m.AppContext, **changes: Any) -> None:
    with ctx.plugin_state as states:
        states[orc_extras.gmail_sorter] = _state(ctx)._replace(**changes)


def _digest(unread: set[str]) -> str:
    return hashlib.md5("\n".join(sorted(unread)).encode(), usedforsecurity=False).hexdigest()


def _notify_unread(ctx: m.AppContext, account: Account, unread: set[str]) -> None:
    notified = _state(ctx).notified
    if not unread:
        _update(ctx, notified=tuple(notice for notice in notified if notice.address != account.address))
        return
    digest = _digest(unread)
    if Notice(account.address, digest) in notified:
        return
    notices = dict(notified) | {account.address: digest}
    _update(ctx, notified=tuple(starmap(Notice, notices.items())))
    ctx.api.notify(
        m.Text(UNREAD, name=account.name, count=len(unread)),
        m.Notification(("gmail-unread", account.name), f"https://mail.google.com/mail/?authuser={account.address}"),
    )
