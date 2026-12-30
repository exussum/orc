import logging
from functools import partial
from types import ModuleType
from typing import NamedTuple, cast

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
    ctx.plugin_state[orc_extras.yolink] = (None,)  # connected: unknown until the first login
    ctx.api.add_state_provider("YoLink Sensor", partial(plugins.leak_state, ctx))
    if not len(ctx.config.devices.Leak):
        _log.info("yolink: no Leak devices in config.ccfg, skipping")
        return
    adapter = cast("type[yosmart.YoLink]", ctx.config.services_for(Services).cloud.YoLink)
    ctx.api.register_adapter(adapter(ctx, partial(plugins._on_connection, ctx)))
    ctx.api.add_listener(partial(plugins._on_event, ctx))


def declare(config: object) -> Declaration:
    return Declaration(
        services=Services,
        setup=[setup],
        button_labels={"Test Leak Alarm": "Test {device} alarm"},
        secrets={"YOLINK_ID": str, "YOLINK_SECRET": str},
    )
