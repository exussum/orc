import asyncio
import atexit
import dataclasses
import functools
import inspect
import logging
import os
import signal
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Any

import orc_queue as oq
from orc_engine import cast
from orc_queue import (
    AnyJob,
    Coordinator,
    Events,
    Job,
    JobQueue,
    MemoryStore,
    Service,
    SqliteStore,
    Store,
    ThreadLane,
    ThreadService,
    aware,
    utcnow,
)

from orc import model as m
from orc.log import ActiveTrigger, LogContext, on_running

if TYPE_CHECKING:
    from orc.dal.interfaces import OnQueueEvent


def check_job(func: Callable[..., Any], payload: Any) -> None:
    """Raises TypeError when orc_queue would fail to run func with this payload, so a mistake shows at the call that queues
    it. orc_queue's run passes only the arguments named ``payload`` and ``ctx``, by keyword, and only those func takes:
    so func may not need any other argument, and a payload is passed only to a func that takes one by that name."""
    name = getattr(func, "__qualname__", repr(func))
    params = inspect.signature(func).parameters
    for param in params.values():
        if param.name in ("payload", "ctx") or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if param.default is param.empty:
            raise TypeError(f"job {name} needs argument {param.name!r}, which orc_queue never passes; take payload or ctx instead")
    takes_payload = params.get("payload") is not None and params["payload"].kind in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY)
    if payload is not None and not takes_payload:
        raise TypeError(f"job {name} is given a payload, but takes no payload parameter; orc_queue would drop it")


class Scheduler:
    def __init__(self, jobs_db: str, tz: tzinfo) -> None:
        self._tz = tz
        self._jobs_db = jobs_db
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self.events = Events()
        oq.on(self.events, oq.Event.RUNNING, on_running)
        self._queues: dict[m.QueueName, JobQueue[Any]] = {}
        self._lane_queues: dict[m.Lane, list[JobQueue[Any]]] = {lane: [] for lane in m.Lane}
        self._services: list[Service] = []
        self._listeners: list[tuple[oq.Event, OnQueueEvent]] = []
        self._thread = threading.Thread(target=self._run, name="orc-queue", daemon=True)
        self.queue(m.Queue.ADHOC, lane=m.Lane.DEVICES)
        self.queue(m.Queue.IOT, lane=m.Lane.DEVICES, persist=True)
        self.queue(m.Queue.FETCH, lane=m.Lane.BACKGROUND)
        self.queue(m.Queue.PRESENCE, lane=m.Lane.BACKGROUND)

    def service(self, fn: Callable[[threading.Event], None], *, name: str) -> None:
        self._services.append(ThreadService(fn, name=name))

    def queue(self, name: m.QueueName, *, lane: m.Lane, persist: bool = False) -> None:
        if self._thread.is_alive():
            raise RuntimeError(f"queue {name!r} registered after start")
        store: Store[Any] = SqliteStore(self._jobs_db, name) if persist else MemoryStore()
        self._queues[name] = JobQueue(self._lock, self._wake, store, 0, self.events, name=name)
        self._lane_queues[lane].append(self._queues[name])

    def start(self, ctx: m.AppContext) -> None:
        for event, fn in self._listeners:
            oq.on(self.events, event, functools.partial(fn, ctx=ctx))
        lanes = [ThreadLane(*queues) for queues in self._lane_queues.values()]
        self._coordinator: Coordinator[Any] = Coordinator(*lanes, services=self._services, context=ctx, paused=True)
        self._thread.start()
        atexit.register(self._coordinator.shutdown, 15)

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException:
            logging.getLogger(__name__).critical("scheduler died, stopping the server", exc_info=True)
            os.kill(os.getppid(), signal.SIGTERM)

    async def _serve(self) -> None:
        self._coordinator.start()
        await self._coordinator.run()

    def resume(self) -> None:
        self._coordinator.resume()

    # fmt: off
    def once(self, func: Any, when: datetime, payload: Any = None, *,
             id: str | None = None, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        check_job(func, payload)
        job = Job(aware(when), None, func, payload, id=id or str(uuid.uuid4()), name=name, meta=LogContext.active())
        with self._lock:
            self._queues[queue].add(job)
        return job
    # fmt: on

    def now(self, func: Any, payload: Any = None, *, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        return self.once(func, utcnow(), payload, name=name, queue=queue)

    def cron(self, func: Any, crontab: str, *, id: str, name: str, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        # Each tick is its own run: the trigger carries, the thread does not.
        check_job(func, None)
        job: AnyJob[Any] = oq.schedule(crontab, self._tz, func, id_template=id, name=name, meta=LogContext(ActiveTrigger.get(), None))
        with self._lock:
            self._queues[queue].add(job)
        return job

    def sync(self, wanted: Iterable[Job[Any]], queue: m.QueueName) -> None:
        jobs = {job.id: job for job in wanted}
        for job in jobs.values():
            check_job(job.fn, job.payload)
        now = utcnow()
        with self._lock:
            queue_ = self._queues[queue]
            queued = {job.id: job for job in queue_.jobs() if isinstance(job, Job)}
            for id, job in queued.items():
                if id not in jobs and job.run_at > now:
                    queue_.remove(id)
            for id, job in jobs.items():
                if (old := queued.get(id)) is None:
                    queue_.add(job)
                    continue
                new = dataclasses.replace(
                    old, run_at=job.run_at, expires_at=job.expires_at, fn=job.fn, payload=job.payload, name=job.name, meta=job.meta
                )
                if new != old:
                    queue_.add(new)

    def cancel(self, id: str, queue: m.QueueName) -> bool:
        return self._coordinator.cancel_job(id, queue)

    def pause_job(self, id: str, disable: bool, queue: m.QueueName) -> bool:
        return self._coordinator.pause_job(id, disable, queue)

    def run_now(self, id: str, queue: m.QueueName, trigger: m.Trigger) -> bool:
        with self._lock:
            job = next((job for job in self._queues[queue].jobs() if job.id == id), None)
            if job is None:
                return False
            meta = cast.instance(job.meta, LogContext).with_trigger(trigger)
            self._queues[queue].add(Job(utcnow(), None, job.fn, job.payload, id=str(uuid.uuid4()), name=job.name, meta=meta))
        return True

    def pause_queue(self, queue: m.QueueName) -> None:
        self._coordinator.pause_queue(queue)

    def release_queue(self, queue: m.QueueName) -> None:
        with self._lock:
            self._queues[queue].resume()

    def jobs(self, queue: m.QueueName) -> list[AnyJob[Any]]:
        with self._lock:
            return self._queues[queue].jobs()

    def queues(self) -> dict[m.QueueName, JobQueue[Any]]:
        return dict(self._queues)

    def clear(self) -> None:
        with self._lock:
            for queue in self._queues.values():
                queue.reset()

    def add_listener(self, event: oq.Event, fn: OnQueueEvent) -> None:
        self._listeners.append((event, fn))
