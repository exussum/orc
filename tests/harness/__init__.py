import string
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orc_queue import api as oq

from orc import model as m
from orc.dal.scheduler import Scheduler
from orc.log import on_running


class Light(m.DeviceEnum):
    KITCHEN = ("1", frozenset([m.Capability.change_level]))
    DEN = ("2", frozenset())
    LAMP = ("3", frozenset())
    STUDY = ("4", frozenset([m.Capability.change_level, m.Capability.color]))


Chromecast = m.DeviceEnum("Chromecast", {"KITCHEN": "kitchen-cast"}, module=__name__)
USB = m.DeviceEnum("USB", {"DESK": "Speaker"}, module=__name__)
AC = m.DeviceEnum("AC", {"BEDROOM": "clip-1"}, module=__name__)
Presence = m.DeviceEnum("Presence", {"ANN": "Ann", "BO": "Bo", "CY": "Cy"}, module=__name__)
Sensor = m.DeviceEnum("Sensor", {"HALL": "5", "PATIO": "7", "FRONT": "8"}, module=__name__)
Button = m.DeviceEnum("Button", {"REMOTE": "6"}, module=__name__)

DEVICES = {
    "Light": Light,
    "Chromecast": Chromecast,
    "USB": USB,
    "AC": AC,
    "Presence": Presence,
    "Sensor": Sensor,
    "Button": Button,
}

FIXTURES = Path(__file__).parent / "fixtures"
HOUSE = FIXTURES / "house"
SCENARIOS = FIXTURES / "scenarios"
LOADER = FIXTURES / "loader"
PLUGINS = FIXTURES / "plugins"

NOW = datetime(2024, 1, 1, 15, tzinfo=UTC)
NOON = datetime(2024, 1, 1, 17, tzinfo=UTC)  # 12:00 America/New_York, the scenario config's tz


def plugin_config(plugin, name: str) -> dict[str, str]:
    return {plugin.CONFIG: (PLUGINS / f"{name}.ccfg").read_text()}


def manual_coordinator(scheduler: Scheduler, ctx: m.AppContext) -> None:
    # pause_job, cancel and run read the coordinator that start() builds; tests never start the scheduler thread
    scheduler._coordinator = oq.ManualCoordinator(*scheduler.queues().values(), context=ctx)


def render(text: m.Text) -> str:
    return _RENDER.format(text.template, **text.values)


def texts(ctx: m.AppContext) -> list[str]:
    return [render(line.text) for line in reversed(ctx.log.lines())]


def queued(ctx: m.AppContext, fn=None):
    jobs = [job for name in ctx.scheduler.queues() for job in ctx.scheduler.jobs(name)]
    return [job for job in jobs if fn is None or job.fn is fn]


def run_job(job, ctx=None):
    on_running(None, job)
    job.context = ctx
    return oq.run(job)


class _RenderFormatter(string.Formatter):
    def convert_field(self, value: Any, conversion: str | None) -> Any:
        return f"`{value}`" if conversion == "c" else super().convert_field(value, conversion)


_RENDER = _RenderFormatter()
