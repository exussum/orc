import hashlib
from datetime import timedelta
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
        scanned = {uid for scan in state.scanned if scan.address == account.address for uid in scan.ids}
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
            _update(ctx, scanned=(*_others(_state(ctx).scanned, account), Scan(account.address, frozenset(scanned))))
        _notify_unread(ctx, account, unread)


def _state(ctx: m.AppContext) -> State:
    return cast.instance(ctx.plugin_state[orc_extras.gmail_sorter], State)


def _update(ctx: m.AppContext, **changes: Any) -> None:
    with ctx.plugin_state as states:
        states[orc_extras.gmail_sorter] = _state(ctx)._replace(**changes)


def _others[T: (Scan, Notice)](rows: tuple[T, ...], account: Account) -> tuple[T, ...]:
    return tuple(row for row in rows if row.address != account.address)


def _digest(unread: set[str]) -> str:
    return hashlib.md5("\n".join(sorted(unread)).encode(), usedforsecurity=False).hexdigest()


def _notify_unread(ctx: m.AppContext, account: Account, unread: set[str]) -> None:
    notified = _state(ctx).notified
    if not unread:
        _update(ctx, notified=_others(notified, account))
        return
    notice = Notice(account.address, _digest(unread))
    if notice in notified:
        return
    _update(ctx, notified=(*_others(notified, account), notice))
    ctx.api.notify(
        m.Text(UNREAD, name=account.name, count=len(unread)),
        m.Notification(("gmail-unread", account.name), f"https://mail.google.com/mail/?authuser={account.address}"),
    )
