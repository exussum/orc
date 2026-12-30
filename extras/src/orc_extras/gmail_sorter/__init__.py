from pathlib import Path
from typing import Any

from command_cfg import array, scalar
from orc_engine import cast

import orc_extras.gmail_sorter
from orc.kernel.declarations import Declaration
from orc.kernel.loader import load_plugin_config
from orc.model import AppContext
from orc_extras.gmail_sorter import plugins, sqlite
from orc_extras.gmail_sorter.model import Account, Classify, Config, Rule, Settings

CONFIG = "orc_extras/gmail_sorter"
GRAMMAR = """
setting <key> <value>
account <name> <address> <password_secret>
rule <account> <sender> <label>
classify <account> <label>
"""
SERIALIZERS: dict[str, scalar | array] = {
    "setting": scalar(Settings, types={"archive_after_days": cast.int, "http_timeout": cast.int}),
    "account": array(Account),
    "rule": array(Rule),
    "classify": array(Classify),
}


def declare(config: Any) -> Declaration:
    accounts = load_plugin_config(CONFIG, config, GRAMMAR, SERIALIZERS).account
    return Declaration(
        setup=[setup],
        secrets={account.password_secret: str for account in accounts},
        scripts=[Path(__file__).parent / "static" / "gmail_sorter.js"],
    )


def setup(ctx: AppContext) -> None:
    cfg = load_plugin_config(CONFIG, ctx.config, GRAMMAR, SERIALIZERS)
    names = sorted(account.name for account in cfg.account)
    for name in sorted({rule.account for rule in cfg.rule} | {line.account for line in cfg.classify}):
        if name not in names:
            raise ValueError(f"Unknown account {name!r}: expected one of {names}")
    sqlite.init_db()
    ctx.plugin_config[orc_extras.gmail_sorter] = Config(cfg.setting, list(cfg.account), list(cfg.rule), list(cfg.classify))
    state = ctx.plugin_state.setdefault(orc_extras.gmail_sorter, {})
    state.setdefault("notified", {})
    state["scanned"] = {}  # not kept over a restart, so that changed rules reach the archived mail again
    plugins.schedule_cron(ctx, cfg.setting.cron)
