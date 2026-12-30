from typing import Any

from orc_engine import cast

import example
from example.model import Config, ExampleJob, Plan, Runtime
from orc.model import AppContext, DeviceStatus, Scheduler


def runtime(ctx: AppContext) -> Runtime:
    """What setup() parsed, and any values that change, are in ctx.plugin_state, keyed by the
    plugin's module, as one tuple of hashable values. A NamedTuple is one."""
    config = cast.instance(ctx.plugin_state[example], Config)
    services = ctx.config.services_for(example.Services)
    return Runtime(
        foo=services.foo,
        bar=services.bar,
        settings=config.settings,
        widgets=config.widgets,
        zones=config.zones,
        foo_key=ctx.config.secrets.other[config.settings.foo_secret],
        bar_key=ctx.config.secrets.other[config.settings.bar_secret],
    )


def widget_names() -> list[str]:
    raise NotImplementedError


def zone_names() -> list[str]:
    raise NotImplementedError


def resolve_target(target: str | None) -> str | None:
    pass


def plan(rt: Runtime, job: ExampleJob, tz: Any) -> Plan:
    raise NotImplementedError


def schedule(scheduler: Scheduler, job: ExampleJob, tz: Any) -> None:
    pass


def status() -> list[DeviceStatus]:
    raise NotImplementedError


def run_job(job: ExampleJob, *, ctx: AppContext) -> None:
    pass


def _dispatch(ctx: AppContext, w: Any, command: Any) -> None:
    pass
