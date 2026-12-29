import argparse
import multiprocessing
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import orc_queue as oq
from granian import Granian
from granian.constants import Interfaces
from granian.log import LogLevels

from orc import _build, api, config
from orc import model as m
from orc.dal import net
from orc.dal.scheduler import Scheduler
from orc.interfaces import inbound
from orc.interfaces.web import OrcFlask, bp, start_request
from orc.kernel.loader import check_secrets
from orc.log import ActiveThread, ActiveTrigger, Log, Message


@dataclass
class Boot:
    log: Log = field(default_factory=lambda: Log(api.local_now, api.notify))
    trigger: m.Trigger = field(default_factory=lambda: m.Trigger("boot", log_source=m.LogSource.SYSTEM))
    thread: UUID = field(default_factory=uuid4)
    started: float | None = None


def flask() -> None:
    parser = argparse.ArgumentParser(prog="orc-dev", description="Build the page assets, then run orc.")
    parser.add_argument("--stubs", action="store_true", help="use a stub for every service, whatever the config says; touches nothing real")
    stubs = parser.parse_args().stubs
    subprocess.run(
        [
            "tailwindcss",
            "-i",
            "src/css/tailwind.src.css",
            "-o",
            "src/orc/static/generated/tailwind.min.css",
            "--minify",
        ],
        check=True,
    )
    subprocess.run([sys.executable, "scripts/build_mac.py"], check=True)
    web(stubs)


def secrets() -> None:
    parser = argparse.ArgumentParser(
        prog="orc-secrets",
        description="Fetch the secrets a config names and check each one the way startup does: "
        "every secret orc and its plugins declare must be set and well-formed. "
        "BWS_ACCESS_TOKEN is the Bitwarden machine token itself, not a URL.",
    )
    parser.add_argument("config", type=Path, help="config.ccfg, or the directory holding it")
    path = parser.parse_args().config
    os.environ["ORC_CONFIG_DIR"] = str(path.parent if path.is_file() else path)
    if token := os.environ.get("BWS_ACCESS_TOKEN"):
        os.environ["BWS_ACCESS_TOKEN"] = "data:," + quote(token, safe="")
    config.load(m.Secrets(), {})
    fetched = config.providers.secrets.fetch_secrets()
    needs = config.registry.secrets
    problems = check_secrets(fetched, needs)
    for name in sorted(needs):
        print(f"{name:<40} {f'bad: {problems[name]}' if name in problems else 'ok'}")
    for name in sorted(set(fetched.other) - set(needs)):
        print(f"{name:<40} unused")
    if problems:
        sys.exit(1)


def web(stubs: bool = False) -> None:
    _split_stderr()
    boot = Boot()
    try:
        app = _build_app(boot, stubs)
    except Exception:
        traceback.print_exc()
        sys.exit(4)
    # fork so the worker inherits the app built above, as gunicorn's did
    multiprocessing.set_start_method("fork", force=True)
    Granian(
        "orc",
        interface=Interfaces.WSGI,
        address="0.0.0.0",
        port=config.settings.port,
        blocking_threads=1,
        log_level=LogLevels.warning,
    ).serve(target_loader=partial(_load, app, boot), wrap_loader=False)


def _split_stderr() -> None:
    saved = os.dup(2)
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 2)
    os.close(devnull)
    sys.stderr = os.fdopen(saved, "w", buffering=1)


def _load(app: OrcFlask, boot: Boot) -> OrcFlask:
    _start_services(app.orc, boot)
    return app


@contextmanager
def _step(boot: Boot, name: str) -> Iterator[None]:
    start = time.perf_counter()
    ActiveTrigger.set(boot.trigger)
    ActiveThread.set(boot.thread)
    yield
    ActiveTrigger.set(boot.trigger)
    ActiveThread.set(boot.thread)
    if boot.started is None:
        boot.started = start
        boot.log.write(m.Text(Message.BOOT))
    boot.log.write(m.Text(Message.BOOT_STEP, name=name, seconds=f"{time.perf_counter() - start:.1f}"))


def setup_scheduler(ctx: m.AppContext) -> None:
    api.rebuild_iot_schedule()
    for job_id, func, crontab, name, queue in (
        ("iot-cron", inbound.rebuild_iot_cron, "10 0 * * *", "Iot Cron", m.Queue.ADHOC),
        ("presence-cron", inbound.check_presence_cron, "5 * * * *", "Presence Cron", m.Queue.PRESENCE),
        ("findhub-cron", inbound.refresh_tag_keys_cron, "0 */4 * * *", "Find Hub Cron", m.Queue.PRESENCE),
        ("stats-cron", inbound.refresh_stats_cron, "*/5 * * * *", "Stats Cron", m.Queue.FETCH),
    ):
        ctx.scheduler.cron(func, crontab, id=job_id, name=name, queue=queue)
    ctx.scheduler.now(inbound.refresh_stats_cron, name="Stats Boot Check", queue=m.Queue.FETCH)
    ctx.scheduler.add_listener(oq.Event.CANCELED, inbound.on_cancelled)
    ctx.scheduler.add_listener(oq.Event.EXPIRED, inbound.on_expired)
    ctx.scheduler.add_listener(oq.Event.FAILED, inbound.on_failed)
    ctx.scheduler.add_listener(oq.Event.SUCCEEDED, inbound.on_succeeded)


def start_devices(ctx: m.AppContext, step: Callable[[str], AbstractContextManager[Any]] = nullcontext) -> None:
    for hook in config.registry.setup_hooks:
        with step(f"{hook.__module__} setup"):
            hook(ctx)
    with step("mqtt start"):
        config.providers.broker.register(config.providers.hub)
        api.add_listener(api.log_external)
        config.providers.broker.start(inbound.on_message)
    with step("ble setup"):
        net.presence.start(config.tags, config.settings.tz, inbound.on_heard)


def _start_services(ctx: m.AppContext, boot: Boot) -> None:
    step = partial(_step, boot)
    ActiveTrigger.set(boot.trigger)
    with step("scheduler setup"):
        setup_scheduler(ctx)
    start_devices(ctx, step)
    if net.presence.tagged:
        ctx.scheduler.service(net.presence.listen, name="ble-listener")
    with step("scheduler start"):
        ctx.scheduler.start(ctx)
    with step("scheduler resume"):
        ctx.scheduler.resume()
    with step("presence check"):
        ActiveTrigger.set(m.Trigger("presence", log_source=m.LogSource.SYSTEM))
        api.schedule_presence_check()
    with step("tag key check"):
        ActiveTrigger.set(m.Trigger("findhub", log_source=m.LogSource.SYSTEM))
        api.schedule_tag_key_refresh()
    assert boot.started is not None
    ActiveTrigger.set(boot.trigger)
    ActiveThread.set(boot.thread)
    boot.log.write(m.Text(Message.BOOT_TOTAL, seconds=f"{time.perf_counter() - boot.started:.1f}"))
    print(f"{api.local_now().isoformat()}: ORC Started", file=sys.stderr, flush=True)


def _build_app(boot: Boot, stubs: bool) -> OrcFlask:
    step = partial(_step, boot)
    with step("config load"):
        config.load(stubs=stubs)
    with step("database init"):
        api.init_db()
        api.load_durations()
    with step("media sync"):
        api.sync_media()

    settings = config.settings
    scheduler = Scheduler(settings.jobs_db, settings.tz)
    ctx = m.AppContext(scheduler, api.runtime(), log=boot.log)
    api.set_ctx(ctx)
    return _build_flask(ctx)


def _build_flask(ctx: m.AppContext) -> OrcFlask:
    app = OrcFlask("orc")
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 3600
    app.orc = ctx
    app.jinja_env.globals.update(build_sha=_build.SHA, build_time=_build.BUILD_TIME)
    app.before_request(start_request)
    app.register_blueprint(bp)
    for plugin, namespace, plugin_bp in config.registry.blueprints:
        app.register_blueprint(plugin_bp, url_prefix=f"/api/{plugin}/{namespace}")
    return app
