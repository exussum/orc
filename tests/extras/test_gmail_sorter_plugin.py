from datetime import UTC, datetime, timedelta

import orc_extras.gmail_sorter
import pytest
from orc_extras.gmail_sorter import model, plugins
from orc_extras.gmail_sorter.model import Classify, Rule

from orc import model as m
from orc.kernel.declarations import Declarations
from tests.harness import plugin_config, render, texts

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def state(ctx) -> model.State:
    ctx.config.plugin_configs = plugin_config(orc_extras.gmail_sorter, "gmail_sorter")
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}
    ctx.api.local_now.side_effect = lambda: NOW
    ctx.plugin_state = {}
    orc_extras.gmail_sorter.setup(ctx)
    return ctx.plugin_state[orc_extras.gmail_sorter]


def test_load_reads_accounts_and_rules(state: model.State) -> None:
    assert state.accounts == [model.Account("alice", "me@gmail.test", "GMAIL_APP_PASSWORD")]
    assert state.rules == [Rule("alice", "*@linkedin.com", "LinkedIn"), Rule("alice", "*ameriprise*", "Ameriprise")]
    assert state.classify == [Classify("alice", "Notices"), Classify("alice", "Interviewing/Recruiter")]


def test_declare_requests_password_secrets() -> None:
    declarations = Declarations()
    declarations.plugin_configs = plugin_config(orc_extras.gmail_sorter, "gmail_sorter")

    orc_extras.gmail_sorter.declare(declarations)

    assert set(declarations.secrets) == {"GMAIL_APP_PASSWORD"}


def test_cron_sorts_with_own_rules(ctx, state, monkeypatch) -> None:
    cycles = []
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: cycles.append(args) or set())

    plugins._run_cycle(ctx=ctx)

    [(address, password, rules, classify, cutoff, scanned)] = cycles
    assert (address, password) == ("me@gmail.test", "placeholder")
    assert (rules, classify) == (state.rules, state.classify)
    assert cutoff == NOW - timedelta(days=7)
    assert scanned is state.scanned["me@gmail.test"]


def test_cron_pushes_unread_count(ctx, state, monkeypatch) -> None:
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: {"a", "b", "c"})

    plugins._run_cycle(ctx=ctx)

    assert [(render(c.args[0]), *c.args[1:]) for c in ctx.api.notify.call_args_list] == [
        ("alice: 3 unread", m.Notification(("gmail-unread", "alice"), "https://mail.google.com/mail/?authuser=me@gmail.test"))
    ]


def test_cron_skips_repeat_of_same_unread_set(ctx, state, monkeypatch) -> None:
    unread = iter([{"a", "b"}, {"b", "a"}, {"a", "b", "c"}])
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: next(unread))

    for _ in range(3):
        plugins._run_cycle(ctx=ctx)

    assert [render(c.args[0]) for c in ctx.api.notify.call_args_list] == ["alice: 2 unread", "alice: 3 unread"]


def test_cron_renotifies_after_mail_read(ctx, state, monkeypatch) -> None:
    unread = iter([{"a"}, set(), {"a"}])
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: next(unread))

    for _ in range(3):
        plugins._run_cycle(ctx=ctx)

    assert [render(c.args[0]) for c in ctx.api.notify.call_args_list] == ["alice: 1 unread", "alice: 1 unread"]


def test_failed_cycle_is_logged(ctx, state, monkeypatch) -> None:
    def fail(*args):
        raise OSError("boom")

    monkeypatch.setattr(plugins.api, "cycle", fail)

    plugins._run_cycle(ctx=ctx)

    assert texts(ctx) == ["Failed: boom"]


def test_load_settings_reads_cron_and_archive(state: model.State) -> None:
    assert state.settings == model.Settings("*/15 * * * *", 7)


def test_cron_registered_with_crontab(ctx, state) -> None:
    [job] = ctx.scheduler.jobs(m.Queue.FETCH)
    assert (job.id, job.name, job.fn.fn) == ("gmail-sorter-cron", "Gmail Sorter", plugins._run_cycle)
