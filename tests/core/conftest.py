import pytest
from harness import AC, USB, Chromecast, Light, Presence, Sensor

import orc
from orc import api
from orc import model as m
from orc.dal import net
from orc.dal.scheduler import Scheduler
from orc.kernel.declarations import Declarations


@pytest.fixture(autouse=True)
def core_registry(monkeypatch: pytest.MonkeyPatch) -> m.Registry:
    decl = Declarations()
    api.declare_core(decl)
    registry = decl.build({"Light": Light, "Chromecast": Chromecast, "USB": USB, "AC": AC, "Presence": Presence, "Sensor": Sensor})
    monkeypatch.setattr(orc.config, "registry", registry)
    return registry


@pytest.fixture(autouse=True)
def reset_presence(monkeypatch: pytest.MonkeyPatch) -> net.Presence:
    presence = net.Presence()
    monkeypatch.setattr(net, "presence", presence)
    monkeypatch.setattr(api, "last_seen", presence.seen)
    return presence


@pytest.fixture(autouse=True)
def ctx(attach_coordinator) -> m.AppContext:
    app = m.AppContext(Scheduler(":memory:", orc.config.settings.tz), api.runtime())
    attach_coordinator(app.scheduler, app)
    api.set_ctx(app)
    return app


@pytest.fixture
def scheduler_coordinator(ctx: m.AppContext, attach_coordinator) -> None:
    attach_coordinator(ctx.scheduler, ctx)
