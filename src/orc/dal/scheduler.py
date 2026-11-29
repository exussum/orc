import asyncio
import atexit
import dataclasses
import functools
import logging
import signal
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Any, override

import orc_queue as oq
from orc_queue import (
    AnyJob,
    Coordinator,
    Events,
    Job,
    JobQueue,
    MemoryStore,
    Service,
    SqliteStore,
    ThreadLane,
    ThreadService,
    aware,
    utcnow,
)

from orc import model as m
from orc.log import ActiveTrigger

if TYPE_CHECKING:
    from orc.dal.interfaces import OnQueueEvent


class Carried:
    """Runs fn with its trigger active. The trigger stays readable as .trigger."""

    def __init__(self, fn: Callable[..., Any], trigger: m.Trigger) -> None:
        self.fn = fn
        self.trigger = trigger
        self.__wrapped__ = fn

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        ActiveTrigger.set(self.trigger)
        try:
            return self.fn(*args, **kwargs)
        finally:
            ActiveTrigger.clear()

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Carried):
            return NotImplemented
        return self.fn == other.fn and self.trigger == other.trigger

    @override
    def __hash__(self) -> int:
        return hash((self.fn, self.trigger))


def _carry_trigger(func: Any) -> Any:
    trigger = ActiveTrigger.get()
    return func if trigger is ActiveTrigger.DEFAULT else Carried(func, trigger)


class Scheduler:
    def __init__(self, jobs_db: str, tz: tzinfo) -> None:
        self._tz = tz
        self._jobs_db = jobs_db
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self.events = Events()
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
        store = SqliteStore(self._jobs_db, name) if persist else MemoryStore()
        self._queues[name] = JobQueue(self._lock, self._wake, store, 0, self.events, name=name)
        self._lane_queues[lane].append(self._queues[name])

    def start(self, ctx: m.AppContext) -> None:
        for event, fn in self._listeners:
            oq.on(self.events, event, functools.partial(fn, ctx=ctx))
        lanes = [ThreadLane(*queues) for queues in self._lane_queues.values()]
        self._coordinator: Coordinator[Any] = Coordinator(*lanes, services=self._services, context=ctx)
        self._thread.start()
        atexit.register(self._coordinator.shutdown, 15)

    def _run(self) -> None:
        try:
            asyncio.run(self._serve())
        except BaseException:
            logging.getLogger(__name__).critical("scheduler died, stopping the server", exc_info=True)
            signal.raise_signal(signal.SIGTERM)

    async def _serve(self) -> None:
        self._coordinator.start()
        await self._coordinator.run()

    def resume(self) -> None:
        self._coordinator.resume()

    # fmt: off
    def once(self, func: Any, when: datetime, payload: Any = None, *,
             id: str | None = None, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        job = Job(aware(when), None, _carry_trigger(func), payload, id=id or str(uuid.uuid4()), name=name)
        with self._lock:
            self._queues[queue].add(job)
        return job
    # fmt: on

    def now(self, func: Any, payload: Any = None, *, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        return self.once(func, utcnow(), payload, name=name, queue=queue)

    def cron(self, func: Any, crontab: str, *, id: str, name: str, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[Any]:
        job = oq.schedule(crontab, self._tz, _carry_trigger(func), id_template=id, name=name)
        with self._lock:
            self._queues[queue].add(job)
        return job

    def sync(self, wanted: Iterable[Job[Any]], queue: m.QueueName) -> None:
        jobs = {job.id: job for job in wanted}
        now = utcnow()
        with self._lock:
            queue_ = self._queues[queue]
            queued = {job.id: job for job in queue_.jobs()}
            for id, old in queued.items():
                if id not in jobs and old.run_at > now:
                    queue_.remove(id)
            for id, job in jobs.items():
                if (old := queued.get(id)) is None:
                    queue_.add(job)
                    continue
                new = dataclasses.replace(old, run_at=job.run_at, expires_at=job.expires_at, fn=job.fn, payload=job.payload, name=job.name)
                if new != old:
                    queue_.add(new)

    def cancel(self, id: str, queue: m.QueueName) -> bool:
        return self._coordinator.cancel_job(id, queue)

    def pause_job(self, id: str, disable: bool, queue: m.QueueName) -> bool:
        return self._coordinator.pause_job(id, disable, queue)

    def run_now(self, id: str, queue: m.QueueName) -> bool:
        with self._lock:
            job = next((job for job in self._queues[queue].jobs() if job.id == id), None)
            if job is None:
                return False
            self._queues[queue].add(Job(utcnow(), None, job.fn, job.payload, id=str(uuid.uuid4()), name=job.name))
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

    def add_listener(self, event: oq.Event, fn: OnQueueEvent) -> None:
        self._listeners.append((event, fn))
