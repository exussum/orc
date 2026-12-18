import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import create_autospec

import pytest
import time_machine

sys.path.insert(0, str(Path(__file__).parents[2] / "examples" / "plugin"))

import orc
from orc import api
from orc import model as m
from orc.dal import net
from orc.dal.scheduler import Scheduler
from orc.kernel.declarations import Declarations

FIXTURE = Path(__file__).parent / "fixture"
NOW = datetime(2024, 1, 1, 15, tzinfo=UTC)

orc.config.load(m.Secrets(), {})


def texts(ctx):
    return [line.text for line in reversed(ctx.log.lines())]


def queued(ctx, fn=None):
    jobs = [job for name in ctx.scheduler.queues() for job in ctx.scheduler.jobs(name)]
    return [job for job in jobs if fn is None or job.fn.fn is fn]


def plugin_config(plugin, name):
    return {plugin.CONFIG: (FIXTURE / f"{name}.ccfg").read_text()}


@pytest.fixture(autouse=True)
def reset_presence(monkeypatch: pytest.MonkeyPatch) -> net.Presence:
    presence = net.Presence()
    monkeypatch.setattr(net, "presence", presence)
    monkeypatch.setattr(api, "last_seen", presence.seen)
    return presence


@pytest.fixture(autouse=True)
def ctx(attach_coordinator) -> m.AppContext:
    scheduler = Scheduler(":memory:", orc.config.settings.tz)
    fake_api = create_autospec(api)
    fake_api.local_now.side_effect = api.local_now
    fake_api.device_state.side_effect = lambda target: next(
        (s for s in fake_api.device_states.return_value if str(s.device.id) == target or s.device.name == target), None
    )
    app = m.AppContext(scheduler, api.runtime(), api=fake_api)
    attach_coordinator(scheduler, app)
    api.set_ctx(app)
    return app


@pytest.fixture
def frozen_clock(ctx, monkeypatch):
    monkeypatch.setattr(orc.config, "settings", orc.config.settings._replace(tz=UTC))
    with time_machine.travel(NOW, tick=False) as frozen:
        ctx.frozen = frozen
        yield frozen


@pytest.fixture(autouse=True)
def _device_enums(request, monkeypatch):
    if enums := getattr(request.module, "DEVICE_ENUMS", None):
        monkeypatch.setattr(orc.config, "registry", Declarations().build(enums))
