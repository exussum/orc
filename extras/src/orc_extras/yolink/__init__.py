import logging
from functools import partial
from types import ModuleType
from typing import Any, NamedTuple

import orc_extras.yolink
from orc.kernel.declarations import Declaration
from orc.model import AppContext
from orc_extras.yolink import plugins
from orc_extras.yolink.dal import yosmart
from orc_extras.yolink.plugins import test_alarm  # noqa: F401

_log = logging.getLogger(__name__)


class Services(NamedTuple):
    cloud: ModuleType = yosmart


def setup(ctx: AppContext) -> None:
    # unknown until the first login: a value kept over a restart would have that login announced as a change
    ctx.plugin_state[orc_extras.yolink] = {"connected": None}
    ctx.api.add_state_provider("YoLink Sensor", partial(plugins.leak_state, ctx))
    if not len(ctx.config.devices.Leak):
        _log.info("yolink: no Leak devices in config.ccfg, skipping")
        return
    ctx.api.register_adapter(ctx.config.services_for(Services).cloud.YoLink(ctx, partial(plugins._on_connection, ctx)))
    ctx.api.add_listener(partial(plugins._on_event, ctx))


def declare(config: Any) -> Declaration:
    return Declaration(
        services=Services,
        setup=[setup],
        button_labels={"Test Leak Alarm": "Test {device} alarm"},
        secrets={"YOLINK_ID": str, "YOLINK_SECRET": str},
    )
