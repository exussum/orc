from datetime import timedelta
from types import SimpleNamespace

import pytest
from orc_extras import gmail_sorter
from orc_extras.gmail_sorter import api, plugins
from orc_extras.gmail_sorter.api import Classify, Rule

from orc import model as m
from orc.kernel.declarations import Declarations

from .conftest import plugin_config


@pytest.fixture
def config_text():
    return plugin_config(gmail_sorter, "gmail_sorter")[gmail_sorter.CONFIG]


def test_load_reads_accounts_and_rules(config_text):
    accounts, rules, classify = gmail_sorter.load(SimpleNamespace(plugin_configs={gmail_sorter.CONFIG: config_text}))

    assert accounts == [gmail_sorter.Account("spence", "me@gmail.test", "GMAIL_APP_PASSWORD")]
    assert rules == [Rule("spence", "*@linkedin.com", "LinkedIn"), Rule("spence", "*ameriprise*", "Ameriprise")]
    assert classify == [Classify("spence", "Notices"), Classify("spence", "Interviewing/Recruiter")]


def test_load_rejects_rule_for_unknown_account():
    text = 'account spence A B\nrule nobody "*@x.test" Label\n'

    with pytest.raises(ValueError, match="Unknown account 'nobody'"):
        gmail_sorter.load(SimpleNamespace(plugin_configs={gmail_sorter.CONFIG: text}))


def test_load_rejects_classify_for_unknown_account():
    text = "account spence A B\nclassify nobody Notices\n"

    with pytest.raises(ValueError, match="Unknown account 'nobody'"):
        gmail_sorter.load(SimpleNamespace(plugin_configs={gmail_sorter.CONFIG: text}))


def test_declare_requests_address_and_password_secrets(config_text):
    declarations = Declarations()
    declarations.plugin_configs = {gmail_sorter.CONFIG: config_text}

    gmail_sorter.declare(declarations)

    assert set(declarations.secrets) == {"GMAIL_APP_PASSWORD"}


def test_cron_run_sorts_each_account_with_its_own_rules(ctx, monkeypatch, config_text):
    cycles = []
    monkeypatch.setattr(api, "cycle", lambda *args: cycles.append(args) or 0)
    ctx.config.plugin_configs = {gmail_sorter.CONFIG: config_text}
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}

    plugins._run_cycle(ctx=ctx)

    [(login, rules, classify, archive_after)] = cycles
    assert login == plugins.Login("spence", "me@gmail.test", "placeholder")
    assert [r.label for r in rules] == ["LinkedIn", "Ameriprise"]
    assert [c.label for c in classify] == ["Notices", "Interviewing/Recruiter"]
    assert archive_after == timedelta(days=7)


def test_cron_pushes_unread_count_under_one_tag(ctx, monkeypatch, config_text):
    monkeypatch.setattr(api, "cycle", lambda login, rules, classify, archive_after: 7)
    ctx.config.plugin_configs = {gmail_sorter.CONFIG: config_text}
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}

    plugins._run_cycle(ctx=ctx)
    plugins._run_cycle(ctx=ctx)

    sent = [c.args for c in ctx.api.notify.call_args_list]
    assert sent == [("7 unread", m.Notification(("gmail-unread", "spence"), "/log/"))] * 2
    ctx.log.write.assert_not_called()


def test_cron_skips_push_when_zero_unread(ctx, monkeypatch, config_text):
    monkeypatch.setattr(api, "cycle", lambda login, rules, classify, archive_after: 0)
    ctx.config.plugin_configs = {gmail_sorter.CONFIG: config_text}
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}

    plugins._run_cycle(ctx=ctx)

    ctx.api.notify.assert_not_called()


def test_cron_logs_a_failed_cycle_and_skips_the_push(ctx, monkeypatch, config_text):
    def fail(login, rules, classify, archive_after):
        raise OSError("boom")

    monkeypatch.setattr(api, "cycle", fail)
    ctx.config.plugin_configs = {gmail_sorter.CONFIG: config_text}
    ctx.config.secrets.other = {"GMAIL_APP_PASSWORD": "placeholder"}

    plugins._run_cycle(ctx=ctx)

    ctx.log.write.assert_called_once_with("Failed: boom")
    ctx.api.notify.assert_not_called()


def test_load_settings_reads_cron_and_archive(config_text):
    settings = gmail_sorter.load_settings(SimpleNamespace(plugin_configs={gmail_sorter.CONFIG: config_text}))

    assert settings == gmail_sorter.Settings("*/15 * * * *", 7)


def test_cron_is_registered_with_configured_crontab(ctx):
    plugins.schedule_cron(ctx, "0 9-17 * * 1-5")

    ctx.scheduler.cron.assert_called_once_with(
        plugins._run_cycle, "0 9-17 * * 1-5", id="gmail-sorter-cron", name="Gmail Sorter", queue=m.Queue.FETCH
    )
