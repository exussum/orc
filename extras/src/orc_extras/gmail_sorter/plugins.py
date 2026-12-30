import hashlib
from collections.abc import MutableMapping
from datetime import timedelta

import orc_extras.gmail_sorter
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.gmail_sorter import api
from orc_extras.gmail_sorter.model import Account, Config, Log

FAILED = "Failed: {exc}"
UNREAD = "{name}: {count} unread"

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(_run_cycle, crontab, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def _run_cycle(payload: None, *, ctx: m.AppContext) -> None:
    config: Config = ctx.plugin_config[orc_extras.gmail_sorter]
    state = ctx.plugin_state[orc_extras.gmail_sorter]
    cutoff = ctx.api.local_now() - timedelta(days=config.settings.archive_after_days)
    for account in config.accounts:
        ActiveTrigger.set(m.Trigger(account.name, log_source=Log.GMAIL))
        scanned = set(state["scanned"].get(account.address, ()))
        try:
            unread = api.cycle(
                account.address,
                ctx.config.secrets.other[account.password_secret],
                [rule for rule in config.rules if rule.account == account.name],
                [line for line in config.classify if line.account == account.name],
                cutoff,
                scanned,
                config.settings.http_timeout,
            )
        except Exception as exc:
            ctx.log.write(m.Text(FAILED, exc=exc))
            continue
        finally:
            state["scanned"][account.address] = frozenset(scanned)
        _notify_unread(ctx, state["notified"], account, unread)


def _digest(unread: set[str]) -> str:
    return hashlib.md5("\n".join(sorted(unread)).encode(), usedforsecurity=False).hexdigest()


def _notify_unread(ctx: m.AppContext, notified: MutableMapping[str, str], account: Account, unread: set[str]) -> None:
    if not unread:
        notified.pop(account.address, None)
        return
    digest = _digest(unread)
    if notified.get(account.address) == digest:
        return
    notified[account.address] = digest
    ctx.api.notify(
        m.Text(UNREAD, name=account.name, count=len(unread)),
        m.Notification(("gmail-unread", account.name), f"https://mail.google.com/mail/?authuser={account.address}"),
    )
