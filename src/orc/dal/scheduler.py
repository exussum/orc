import asyncio
import atexit
import dataclasses
import functools
import logging
import os
import signal
import threading
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo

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
    Store,
    ThreadLane,
    ThreadService,
    aware,
    utcnow,
)

from orc import model as m
from orc.log import ActiveTrigger, LogContext, context_of, on_running


class Scheduler:
    def __init__(self, jobs_db: str, tz: tzinfo) -> None:
        self._tz = tz
        self._jobs_db = jobs_db
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self.events = Events()
        oq.on(self.events, oq.Event.RUNNING, on_running)
        self._queues: dict[m.QueueName, JobQueue[object]] = {}
        self._lane_queues: dict[m.Lane, list[JobQueue[object]]] = {lane: [] for lane in m.Lane}
        self._services: list[Service] = []
        self._listeners: list[tuple[oq.Event, m.OnQueueEvent | m.OnFailed]] = []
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
        store: Store[object] = SqliteStore(self._jobs_db, name) if persist else MemoryStore()
        self._queues[name] = JobQueue(self._lock, self._wake, store, 0, self.events, name=name)
        self._lane_queues[lane].append(self._queues[name])

    def start(self, ctx: m.AppContext) -> None:
        for event, fn in self._listeners:
            oq.on(self.events, event, functools.partial(fn, ctx=ctx))
        lanes = [ThreadLane(*queues) for queues in self._lane_queues.values()]
        self._coordinator: Coordinator[object] = Coordinator(*lanes, services=self._services, context=ctx, paused=True)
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
    def once[T](self, func: m.JobFunc[T], when: datetime, payload: T | None = None, *,
             id: str | None = None, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[object]:
        job: Job[object] = Job(aware(when), None, func, payload, id=id or str(uuid.uuid7()), name=name, meta=LogContext.active())
        with self._lock:
            self._queues[queue].add(job)
        return job
    # fmt: on

    def now[T](
        self, func: m.JobFunc[T], payload: T | None = None, *, name: str | None = None, queue: m.QueueName = m.Queue.ADHOC
    ) -> AnyJob[object]:
        return self.once(func, utcnow(), payload, name=name, queue=queue)

    def cron(self, func: m.JobFunc[None], crontab: str, *, id: str, name: str, queue: m.QueueName = m.Queue.ADHOC) -> AnyJob[object]:
        # Each tick is its own run: the trigger carries, the thread does not.
        job: AnyJob[object] = oq.schedule(crontab, self._tz, func, id_template=id, name=name, meta=LogContext(ActiveTrigger.get(), None))
        with self._lock:
            self._queues[queue].add(job)
        return job

    def sync(self, wanted: Iterable[Job[object]], queue: m.QueueName) -> None:
        jobs = {job.id: job for job in wanted}
        now = utcnow()
        with self._lock:
            queue_ = self._queues[queue]
            queued = {job.id: job for job in queue_.jobs() if not m.is_cron(job)}
            for id, job in queued.items():
                if id not in jobs and job.run_at > now:
                    queue_.remove(id)
            for id, job in jobs.items():
                if (old := queued.get(id)) is None:
                    queue_.add(job)
                    continue
                fn: m.JobFunc[object] = job.fn
                meta: object = job.meta
                new = dataclasses.replace(
                    old, run_at=job.run_at, expires_at=job.expires_at, fn=fn, payload=job.payload, name=job.name, meta=meta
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
            fn: m.JobFunc[object] = job.fn
            meta = context_of(job).with_trigger(trigger)
            self._queues[queue].add(Job(utcnow(), None, fn, job.payload, id=str(uuid.uuid4()), name=job.name, meta=meta))
        return True

    def pause_queue(self, queue: m.QueueName) -> None:
        self._coordinator.pause_queue(queue)

    def release_queue(self, queue: m.QueueName) -> None:
        with self._lock:
            self._queues[queue].resume()

    def jobs(self, queue: m.QueueName) -> list[AnyJob[object]]:
        with self._lock:
            return self._queues[queue].jobs()

    def queues(self) -> dict[m.QueueName, JobQueue[object]]:
        return dict(self._queues)

    def clear(self) -> None:
        with self._lock:
            for queue in self._queues.values():
                queue.reset()

    def add_listener(self, event: oq.Event, fn: m.OnQueueEvent | m.OnFailed) -> None:
        self._listeners.append((event, fn))
