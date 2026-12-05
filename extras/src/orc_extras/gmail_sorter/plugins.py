from datetime import timedelta

import orc_extras.gmail_sorter
from orc import model as m
from orc.log import ActiveTrigger
from orc_extras.gmail_sorter import api
from orc_extras.gmail_sorter.model import Account, Log, State

CRON_ID = "gmail-sorter-cron"
CRON_NAME = "Gmail Sorter"


def schedule_cron(ctx: m.AppContext, crontab: str) -> None:
    ctx.scheduler.cron(_run_cycle, crontab, id=CRON_ID, name=CRON_NAME, queue=m.Queue.FETCH)


def _run_cycle(*, ctx: m.AppContext) -> None:
    state: State = ctx.plugin_state[orc_extras.gmail_sorter]
    cutoff = ctx.api.local_now() - timedelta(days=state.settings.archive_after_days)
    for account in state.accounts:
        ActiveTrigger.set(m.Integration(account.name, log_source=Log.GMAIL))
        try:
            unread = api.cycle(
                account.address,
                ctx.config.secrets.other[account.password_secret],
                [rule for rule in state.rules if rule.account == account.name],
                [line for line in state.classify if line.account == account.name],
                cutoff,
                state.scanned.setdefault(account.address, set()),
            )
        except Exception as exc:
            ctx.log.write(f"Failed: {exc}")
            continue
        _notify_unread(ctx, account, unread)


def _notify_unread(ctx: m.AppContext, account: Account, unread: int) -> None:
    if unread == 0:
        return
    ctx.api.notify(f"{unread} unread", m.Notification(("gmail-unread", account.name), "/log/"))
