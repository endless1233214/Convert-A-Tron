"""Single-workspace background runner for the opt-in queue."""
from __future__ import annotations

import asyncio
import errno
import os
import sqlite3

import anyio
from fastapi import HTTPException

from .jobs import Job
from .queue_progress import read_media_time
from .queue_publication import publish_candidate
from .queue_storage import MIB, verify_input
from .queue_store import QueueError
from .supervision import Attempt, Outcome
from .worker_result import load_identification


def read_identification(finished) -> dict:
    with finished.publication(finished.generation):
        pass
    path = finished.attempt.path
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return load_identification(Job(path, directory))
    finally:
        os.close(directory)


class QueueRunner:
    def __init__(self, store):
        self.store = store
        self.wake = asyncio.Event()
        self.stopping = False
        self.status = None

    def decorate_status(self, job: dict) -> None:
        if job["state"] == "running" and self.status is not None and self.status["id"] == job["id"]:
            job["phase"] = self.status["phase"]
            if self.status["media_time_ms"] is not None:
                job["media_time_ms"] = self.status["media_time_ms"]

    def notify(self) -> None:
        self.wake.set()

    async def run(self) -> None:
        try:
            while not self.stopping:
                self.wake.clear()
                try:
                    await self.store.call(self.store.sweep, critical=True)
                    claim = await self.store.call(self.store.claim, critical=True)
                except sqlite3.Error as exc:
                    # No worker is live here. Retain all ledger charges and retry boundedly.
                    if (getattr(exc, 'sqlite_errorcode', 0) & 255) != sqlite3.SQLITE_FULL:
                        raise
                    claim = None
                if claim is not None:
                    try:
                        await self.execute(claim)
                    finally:
                        self.status = None
                    continue
                with anyio.move_on_after(2):
                    await self.wake.wait()
        except Exception:
            self.store.lifetime.request_shutdown()
            raise

    async def settle(self, claim, **kwargs) -> None:
        await self.store.call(lambda: self.store.settle(claim['id'], claim['generation'], **kwargs), critical=True)

    async def execute(self, claim: dict) -> None:
        job, generation = claim['id'], claim['generation']
        source = self.store.mounts.data / 'objects' / claim['object_key']
        route = claim['selected']
        try:
            input_identity = await anyio.to_thread.run_sync(verify_input, source, claim['bytes'], claim['digest'])
        except (OSError, RuntimeError):
            await self.settle(claim, failure='retained_input_integrity')
            return
        if self.stopping or await self.store.call(self.store.check_claim, job, generation, critical=True):
            await self.settle(claim, interrupted=True)
            return
        try:
            attempt = await anyio.to_thread.run_sync(
                lambda: Attempt.create(claim['workspace'], source, generation=generation))
        except OSError as exc:
            await self.settle(claim, failure='storage_exhausted' if exc.errno in (errno.ENOSPC, errno.EDQUOT)
                              else 'workspace_unavailable')
            return
        arguments = ('identify', 'upload', 'json') if route is None else (route.operation, route.source, route.destination)
        if claim['raw_options']:
            arguments += (claim['raw_options'],)
        self.store.fault('attempt_before_launch')
        running = await anyio.to_thread.run_sync(lambda: attempt.start(
            self.store.lifetime, 'app.retained_worker:run', claim['timeout'], arguments=arguments,
            output_limit_mb=self.store.result_limit // MIB, input_identity=input_identity))
        self.store.fault('attempt_launched')
        if route is not None:
            self.status = {"id": job, "phase": "converting", "media_time_ms": None}
        waiter = asyncio.create_task(asyncio.to_thread(running.wait))
        next_sweep = self.store.monotonic() + 2
        try:
            while not waiter.done():
                self.wake.clear()
                if self.stopping or await self.store.call(self.store.check_claim, job, generation, critical=True):
                    await anyio.to_thread.run_sync(running.cancel)
                if self.store.monotonic() >= next_sweep:
                    try:
                        await self.store.call(self.store.sweep, critical=True)
                    except sqlite3.Error as exc:
                        if (getattr(exc, 'sqlite_errorcode', 0) & 255) != sqlite3.SQLITE_FULL:
                            raise
                    next_sweep = self.store.monotonic() + 2
                if route is not None and route.engine == "media.ffmpeg":
                    sample = await anyio.to_thread.run_sync(read_media_time, attempt.path)
                    if sample is not None and sample > (self.status["media_time_ms"] or 0):
                        self.status["media_time_ms"] = sample
                notification = asyncio.create_task(self.wake.wait())
                try:
                    await asyncio.wait((waiter, notification), timeout=0.25, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    notification.cancel()
                    await asyncio.gather(notification, return_exceptions=True)
        finally:
            if not waiter.done():
                await anyio.to_thread.run_sync(running.cancel)
            finished = await asyncio.shield(waiter)
        self.store.fault('attempt_reaped')
        if finished.outcome is Outcome.UNCERTAIN:
            raise RuntimeError('Worker teardown is unconfirmed')
        if self.stopping or finished.outcome is Outcome.CANCELLED:
            await self.settle(claim, interrupted=True)
        elif finished.outcome is not Outcome.SUCCESS:
            reason = {Outcome.FAILURE: 'conversion_failed' if route else 'identification_failed',
                      Outcome.TIMEOUT: 'timeout', Outcome.STORAGE: 'storage_exhausted'}[finished.outcome]
            await self.settle(claim, failure=reason)
        else:
            await self.finalize(claim, finished)

    async def finalize(self, claim, finished) -> None:
        route = claim['selected']
        if route is None:
            try:
                detected = await anyio.to_thread.run_sync(read_identification, finished)
            except (OSError, ValueError, HTTPException):
                await self.settle(claim, failure='invalid_identification')
                return
            await self.settle(claim, detected=detected)
            return
        self.status = {"id": claim["id"], "phase": "finalizing", "media_time_ms": None}
        try:
            await publish_candidate(self.store, claim['id'], claim['publication'], finished, route.destination)
        except (OSError, ValueError, RuntimeError, HTTPException, QueueError) as exc:
            if (isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)
                    or isinstance(exc, QueueError) and exc.status == 507):
                failure = 'storage_exhausted'
            elif isinstance(exc, (HTTPException, ValueError)):
                failure = 'invalid_output'
            else:
                failure = 'publication_failed'
            await self.settle(claim, failure=failure)
