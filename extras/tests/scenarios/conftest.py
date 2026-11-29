import itertools
import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch
from uuid import NAMESPACE_OID, uuid5

import pytest
import time_machine
from flask import Flask
from orc_queue import Event, ManualCoordinator

import orc
from orc import api, config, security
from orc import model as m
from orc.dal import broker, net, sqlite
from orc.dal.mqtt import hubitat
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound
from orc.interfaces.web import bp
from orc.log import ActiveTrigger
from orc.plugins import battery, buttons

MONDAY_AFTERNOON = datetime(2026, 1, 5, 15, tzinfo=config.settings.tz)
HUB = {
    target: (str(hub_id), frozenset())
    for hub_id, target in enumerate(
        ("bedroom lamp", "living room desk", "kitchen", "hall", "porch", "office", "scene", "front door motion sensor", "balcony door"), 1
    )
}


class ManualScheduler(Scheduler):
    _ids = itertools.count()

    def once(self, func, when, payload=None, *, id=None, name=None, queue=m.Queue.ADHOC):
        return super().once(func, when, payload, id=id or f"{next(self._ids):09}", name=name, queue=queue)

    def start(self, ctx):
        self._coordinator = ManualCoordinator(*self._queues.values(), context=ctx)

    def run_until(self, when, tick):
        self._coordinator.run_until(when, tick=tick)


class TriggerKey(NamedTuple):
    kind: type
    name: str
    log_source: m.LogSourceEnum | None


def trigger_key(trigger):
    return TriggerKey(type(trigger), trigger.name, None if isinstance(trigger, m.Broker) else trigger.log_source)


class House:
    def __init__(self, ctx, client, frozen, listeners, dispatched, lan, probed, reachable, pushed):
        self.ctx = ctx
        self.client = client
        self.frozen = frozen
        self.listeners = listeners
        self.dispatched = dispatched
        self.lan = lan
        self.probed = probed
        self.reachable = reachable
        self.pushed = pushed
        self.reported = {(light, "switch"): m.OFF for light in orc.Light} | {(sensor, "motion"): "inactive" for sensor in orc.Sensor}

    def tick(self, **delta):
        self.ctx.scheduler.run_until(api.local_now() + timedelta(**delta), self.frozen.move_to)

    def entrance_sensor(self, event):
        self.report(orc.Sensor.ENTRANCE_SENSOR, "motion", event)

    def walk_in(self, **after):
        self.entrance_sensor("active")
        self.tick(seconds=30)
        self.entrance_sensor("inactive")
        self.tick(**(after or {"minutes": 2}))

    def drop(self, device, attribute, new):
        self.reported[(device, attribute)] = new

    def come_home(self, name):
        self.lan.clear()
        self.advertise(name)
        self.tick(hours=1)

    def advertise(self, name):
        now = api.local_now()
        if name not in net.presence._tags:
            net.presence.tagged |= {name}
            net.presence.set_key(name, m.BleKey(name.encode().ljust(32, b"\0"), int(now.timestamp()) - 5000))
        key = net.presence._tags[name]
        frame = bytes([0x40]) + security.fmdn_eids(key.eik, int(now.timestamp()) - key.anchor)[1]
        net.presence._index = net._eid_index(net.presence._tags, net.presence._clocks.copy(), now)
        net.presence._seen(SimpleNamespace(address=f"{name}-tag"), SimpleNamespace(service_data={net.FMDN_SERVICE_UUID: frame}))
        self.reachable.add(name)

    def leave(self, name):
        self.reachable.discard(name)

    def scan(self):
        api.check_presence(m.Query("lan", log_source=m.LogSource.SYSTEM))

    def report(self, device, attribute, new):
        old = self.reported.get((device, attribute))
        state = m.DeviceState(m.Device(device.value, device.label, "hubitat"), {attribute: new}, None)
        ActiveTrigger.set(
            m.Broker(str(device.value), origin="hubitat", id=uuid5(NAMESPACE_OID, str(device.value)), log_source=m.LogSource.EXTERNAL)
        )
        for listener in self.listeners:
            listener(m.Status(state.device, attribute, old, new, hubitat.HubitatSource.HUBITAT))
        self.reported[(device, attribute)] = new
        self.ctx.scheduler.run_until(api.local_now(), self.frozen.move_to)

    def press(self, path):
        assert self.client.get(path).status_code == 200
        self.ctx.scheduler.run_until(api.local_now(), self.frozen.move_to)

    @staticmethod
    def like(trigger):
        return trigger_key(trigger)

    @staticmethod
    def broker(device):
        return TriggerKey(m.Broker, str(device.value), None)

    @staticmethod
    def log():
        return [
            (trigger_key(entry.trigger), entry.action, [child.action for child in entry.children])
            for entry in reversed(api.context().log.rows())
        ]


@pytest.fixture
def house(request, monkeypatch, tmp_path):
    sample = os.environ.get("ORC_CONFIG_DIR", "src")
    _load(str(Path(__file__).parent), HUB)
    try:
        monkeypatch.setattr(config, "settings", config.settings._replace(jobs_db=str(tmp_path / "state.sqlite")))
        sqlite.init_db()
        broker.adapters.clear()
        broker.status_listeners.clear()
        net.presence.__init__()
        net.presence._tz = config.settings.tz
        net.presence.start(config.tags, config.settings.tz, inbound.on_heard)

        scheduler = ManualScheduler(config.settings.jobs_db, config.settings.tz)
        scheduler.add_listener(Event.EXPIRED, inbound.on_expired)
        ctx = m.AppContext(scheduler=scheduler, engine=api.runtime())
        scheduler.start(ctx)
        api.set_ctx(ctx)

        app = Flask(__name__)
        app.register_blueprint(bp)
        app.orc = ctx

        listeners, dispatched, lan, pushed = [], [], {"Alice"}, []
        ActiveTrigger.set(m.Manual("notify", log_source=m.LogSource.SYSTEM))
        api.subscribe_push(m.PushSubscription("https://push.example/house", "public-key", "auth-secret"))
        push = SimpleNamespace(public_key=lambda: "", send=lambda subscription, title, body, tag: pushed.append(body))
        dispatch = api.dispatch
        probed, reachable = [], set()
        real_probe = net.Presence.probe

        def probe(presence, names):
            probed.extend(sorted(names))
            for name in sorted(names & reachable):
                house.advertise(name)
            real_probe(presence, names)

        def record(commands, *args, **kwargs):
            dispatched.append(commands)
            return dispatch(commands, *args, **kwargs)

        config.providers.broker.register(
            SimpleNamespace(
                namespaces=(),
                device_types=("AC",),
                attach=lambda publish: None,
                snapshot=lambda: [],
            )
        )
        with (
            patch.object(broker, "add_status_listener", side_effect=listeners.append),
            patch.object(config.providers.broker, "command"),
            patch.object(api, "dispatch", side_effect=record),
            patch.object(net, "scan_presence", side_effect=lambda pairs: (set(lan), [])),
            patch.object(net.Presence, "probe", probe),
            patch.object(net, "_PROBE_SECONDS", 0),
            patch.object(config, "providers", config.providers._replace(push=push)),
            time_machine.travel(MONDAY_AFTERNOON, tick=False) as frozen,
        ):
            house = House(ctx, app.test_client(), frozen, listeners, dispatched, lan, probed, reachable, pushed)
            marker = request.node.get_closest_marker("plugins")
            for name, variant in marker.kwargs.items():
                config.plugin_configs[f"orc_extras/{name}"] = config.plugin_configs[f"orc_extras/{variant}"]
            for plugin in marker.args:
                plugin.setup(ctx)
            for listener in (buttons, battery):
                listener.setup(ctx)
            listeners.append(api.log_external)
            yield house
    finally:
        _load(sample, {})


def _load(config_dir, hub):
    os.environ["ORC_CONFIG_DIR"] = config_dir
    config.load(m.Secrets(), hub)
