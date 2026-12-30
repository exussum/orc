from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import orc_extras.gmail_sorter
import pytest
from orc_extras.gmail_sorter import model, plugins
from orc_extras.gmail_sorter.model import Classify, Rule

from orc import model as m
from orc.dal.state import PluginState
from tests.harness import plugin_config, render, texts

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def state(ctx) -> model.State:
    ctx.config.plugin_configs = plugin_config(orc_extras.gmail_sorter, "gmail_sorter")
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}
    ctx.api.local_now.side_effect = lambda: NOW
    orc_extras.gmail_sorter.setup(ctx)
    return ctx.plugin_memory[orc_extras.gmail_sorter]


def test_load_reads_accounts_rules_settings(state: model.State) -> None:
    assert state.settings == model.Settings("*/15 * * * *", 7, 120)
    assert state.accounts == [model.Account("alice", "me@gmail.test", "GMAIL_APP_PASSWORD")]
    assert state.rules == [Rule("alice", "*@linkedin.com", "LinkedIn"), Rule("alice", "*ameriprise*", "Ameriprise")]
    assert state.classify == [Classify("alice", "Notices"), Classify("alice", "Interviewing/Recruiter")]


def test_declare_requests_password_secrets() -> None:
    config = SimpleNamespace(plugin_configs=plugin_config(orc_extras.gmail_sorter, "gmail_sorter"))

    assert set(orc_extras.gmail_sorter.declare(config).secrets) == {"GMAIL_APP_PASSWORD"}


def test_cron_sorts_with_own_rules(ctx, state, monkeypatch) -> None:
    cycles = []
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: cycles.append(args) or set())

    plugins._run_cycle(None, ctx=ctx)

    [(address, password, rules, classify, cutoff, scanned, timeout)] = cycles
    assert (address, password) == ("me@gmail.test", "placeholder")
    assert timeout == 120
    assert (rules, classify) == (state.rules, state.classify)
    assert cutoff == NOW - timedelta(days=7)
    assert scanned is state.scanned["me@gmail.test"]


def test_cron_pushes_unread_count(ctx, state, monkeypatch) -> None:
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: {"a", "b", "c"})

    plugins._run_cycle(None, ctx=ctx)

    assert [(render(c.args[0]), *c.args[1:]) for c in ctx.api.notify.call_args_list] == [
        ("alice: 3 unread", m.Notification(("gmail-unread", "alice"), "https://mail.google.com/mail/?authuser=me@gmail.test"))
    ]


@pytest.mark.parametrize(
    ("cycles", "notified"),
    [
        ([{"a", "b"}, {"b", "a"}, {"a", "b", "c"}], ["alice: 2 unread", "alice: 3 unread"]),
        ([{"a"}, set(), {"a"}], ["alice: 1 unread", "alice: 1 unread"]),
    ],
    ids=["repeat_set_skipped", "renotify_after_read"],
)
def test_cron_notifies_on_new_unread(ctx, state, monkeypatch, cycles, notified) -> None:
    unread = iter(cycles)
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: next(unread))

    for _ in cycles:
        plugins._run_cycle(None, ctx=ctx)

    assert [render(c.args[0]) for c in ctx.api.notify.call_args_list] == notified


def test_same_unread_not_repeated_after_restart(ctx, state, monkeypatch) -> None:
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: {"a"})
    plugins._run_cycle(None, ctx=ctx)
    ctx.plugin_state = PluginState()
    plugins._run_cycle(None, ctx=ctx)
    assert ctx.api.notify.call_count == 1


def test_failed_cycle_is_logged(ctx, state, monkeypatch) -> None:
    def fail(*args):
        raise OSError("boom")

    monkeypatch.setattr(plugins.api, "cycle", fail)

    plugins._run_cycle(None, ctx=ctx)

    assert texts(ctx) == ["Failed: boom"]


def test_cron_registered_with_crontab(ctx, state) -> None:
    [job] = ctx.scheduler.jobs(m.Queue.FETCH)
    assert (job.id, job.name, job.fn) == ("gmail-sorter-cron", "Gmail Sorter", plugins._run_cycle)
