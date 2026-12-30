from pathlib import Path

import orc_extras.gmail_sorter
from orc.kernel.declarations import Declaration
from orc.kernel.grammar import Kind, array, integer, scalar
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext, PluginConfigs
from orc_extras.gmail_sorter import plugins, sqlite
from orc_extras.gmail_sorter.model import Account, Classify, Rule, Settings, State

CONFIG = "orc_extras/gmail_sorter"
GRAMMAR = """
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
classify <account> <label>
"""
SERIALIZERS: dict[str, Kind] = {
    "setting": scalar(Settings, types={"archive_after_days": integer, "http_timeout": integer}),
    "account": array(Account),
    "rule": array(Rule),
    "classify": array(Classify),
}


def declare(config: PluginConfigs) -> Declaration:
    accounts: list[Account] = load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS).account
    return Declaration(
        setup=[setup],
        secrets={account.password_secret: str for account in accounts},
        scripts=[Path(__file__).parent / "static" / "gmail_sorter.js"],
    )


def setup(ctx: AppContext) -> None:
    cfg = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    settings: Settings = cfg.setting
    accounts: list[Account] = cfg.account
    rules: list[Rule] = cfg.rule
    classify: list[Classify] = cfg.classify
    names = sorted(account.name for account in accounts)
    for name in sorted({rule.account for rule in rules} | {line.account for line in classify}):
        if name not in names:
            raise ValueError(f"Unknown account {name!r}: expected one of {names}")
    sqlite.init_db()
    ctx.plugin_memory[orc_extras.gmail_sorter] = State(settings, accounts, rules, classify)
    plugins.schedule_cron(ctx, settings.cron)
