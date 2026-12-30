from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import orc_extras.gmail_sorter
import pytest
from orc_extras.gmail_sorter import model, plugins
from orc_extras.gmail_sorter.model import Classify, Rule

from orc import model as m
from tests.harness import plugin_config, render, texts

NOW = datetime(2026, 12, 10, 12, tzinfo=UTC)


@pytest.fixture
def config(ctx) -> model.Config:
    ctx.config.plugin_configs = plugin_config(orc_extras.gmail_sorter, "gmail_sorter")
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}
    ctx.api.local_now.side_effect = lambda: NOW
    orc_extras.gmail_sorter.setup(ctx)
    return ctx.plugin_config[orc_extras.gmail_sorter]


def test_load_reads_accounts_rules_settings(config: model.Config) -> None:
    assert config.settings == model.Settings("*/15 * * * *", 7, 120)
    assert config.accounts == [model.Account("alice", "me@gmail.test", "GMAIL_APP_PASSWORD")]
    assert config.rules == [Rule("alice", "*@linkedin.com", "LinkedIn"), Rule("alice", "*ameriprise*", "Ameriprise")]
    assert config.classify == [Classify("alice", "Notices"), Classify("alice", "Interviewing/Recruiter")]


def test_declare_requests_password_secrets() -> None:
    config = SimpleNamespace(plugin_configs=plugin_config(orc_extras.gmail_sorter, "gmail_sorter"))

    assert set(orc_extras.gmail_sorter.declare(config).secrets) == {"GMAIL_APP_PASSWORD"}


def test_cron_sorts_with_own_rules(ctx, config, monkeypatch) -> None:
    cycles = []
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: cycles.append(args) or set())

    plugins._run_cycle(None, ctx=ctx)

    [(address, password, rules, classify, cutoff, scanned, timeout)] = cycles
    assert (address, password) == ("me@gmail.test", "placeholder")
    assert timeout == 120
    assert (rules, classify) == (config.rules, config.classify)
    assert cutoff == NOW - timedelta(days=7)
    assert scanned == set()


def test_scanned_mail_is_skipped_next_cycle(ctx, config, monkeypatch) -> None:
    _scan(ctx, monkeypatch, "1")
    assert _scan(ctx, monkeypatch, "2") == {"1"}


def test_restart_scans_archive_again(ctx, config, monkeypatch) -> None:
    _scan(ctx, monkeypatch, "1")
    orc_extras.gmail_sorter.setup(ctx)
    assert _scan(ctx, monkeypatch, "1") == set()


def test_scanned_mail_survives_failed_cycle(ctx, config, monkeypatch) -> None:
    _scan(ctx, monkeypatch, "1", error=OSError("boom"))
    assert _scan(ctx, monkeypatch, "2") == {"1"}


def test_cron_pushes_unread_count(ctx, config, monkeypatch) -> None:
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
def test_cron_notifies_on_new_unread(ctx, config, monkeypatch, cycles, notified) -> None:
    unread = iter(cycles)
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: next(unread))

    for _ in cycles:
        plugins._run_cycle(None, ctx=ctx)

    assert [render(c.args[0]) for c in ctx.api.notify.call_args_list] == notified


def test_same_unread_not_repeated_after_restart(ctx, config, monkeypatch) -> None:
    monkeypatch.setattr(plugins.api, "cycle", lambda *args: {"a"})
    plugins._run_cycle(None, ctx=ctx)
    orc_extras.gmail_sorter.setup(ctx)
    plugins._run_cycle(None, ctx=ctx)
    assert ctx.api.notify.call_count == 1


def test_failed_cycle_is_logged(ctx, config, monkeypatch) -> None:
    def fail(*args):
        raise OSError("boom")

    monkeypatch.setattr(plugins.api, "cycle", fail)

    plugins._run_cycle(None, ctx=ctx)

    assert texts(ctx) == ["Failed: boom"]


def test_cron_registered_with_crontab(ctx, config) -> None:
    [job] = ctx.scheduler.jobs(m.Queue.FETCH)
    assert (job.id, job.name, job.fn) == ("gmail-sorter-cron", "Gmail Sorter", plugins._run_cycle)


def _scan(ctx, monkeypatch, found, error=None) -> set[str]:
    """Runs a cycle that finds one archived mail, and returns the mail it was told to skip."""
    skipped: set[str] = set()

    def cycle(*args) -> set[str]:
        scanned = args[5]
        skipped.update(scanned)
        scanned.add(found)
        if error:
            raise error
        return set()

    monkeypatch.setattr(plugins.api, "cycle", cycle)
    plugins._run_cycle(None, ctx=ctx)
    return skipped
