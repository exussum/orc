from typing import Any

import example
from example.model import Config, ExampleJob, Plan, Runtime
from orc.model import AppContext, DeviceStatus, Scheduler


def runtime(ctx: AppContext) -> Runtime:
    """What setup() parsed is in ctx.plugin_memory, keyed by the plugin's module. Anything the plugin has to remember over
    a restart goes in ctx.plugin_state instead, under the same key: one tuple of plain values, saved to SQLite."""
    config: Config = ctx.plugin_memory[example]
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
