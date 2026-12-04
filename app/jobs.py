from __future__ import annotations

import fcntl
import logging
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import anyio
from starlette.responses import JSONResponse

from . import config

UPLOAD_PATHS = {"/api/convert", "/api/strip-metadata", "/api/merge-pdf", "/api/pdf-to-images", "/api/identify"}
STAGED_PATHS = {("POST", "/api/staged/convert"), ("DELETE", "/api/staged")}
JOB_NAME = re.compile(r"[a-f0-9]{32}")
logger = logging.getLogger(__name__)


def open_job_directory(path: Path) -> int:
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


@dataclass
class Job:
    path: Path
    lock: int

    @classmethod
    def create(cls) -> Job:
        config.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        path = config.JOBS_DIR / uuid.uuid4().hex
        path.mkdir(mode=0o700)
        fd = None
        try:
            fd = open_job_directory(path)
            fcntl.flock(fd, fcntl.LOCK_EX)
            return cls(path, fd)
        except BaseException:
            if fd is not None:
                os.close(fd)
            shutil.rmtree(path, ignore_errors=True)
            raise

    def close(self) -> None:
        try:
            shutil.rmtree(self.path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Job cleanup deferred to the sweeper")
        finally:
            os.close(self.lock)


def sweep_jobs(*, orphaned: bool = False) -> None:
    config.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - config.JOB_TTL_MINUTES * 60
    for path in config.JOBS_DIR.iterdir():
        if not JOB_NAME.fullmatch(path.name):
            continue
        try:
            fd = open_job_directory(path)
        except OSError:
            continue
        try:
            # Active uploads, conversions, and response streams hold this lock.
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if orphaned or os.fstat(fd).st_mtime < cutoff:
                shutil.rmtree(path)
        except (FileNotFoundError, BlockingIOError):
            continue
        except OSError:
            logger.warning("Could not remove an abandoned job")
        finally:
            os.close(fd)


async def periodic_sweep() -> None:
    while True:
        await anyio.sleep(config.JOB_SWEEP_SECONDS)
        try:
            await anyio.to_thread.run_sync(sweep_jobs)
        except OSError:
            logger.warning("Job sweep could not access the data directory")


class JobAdmission:
    """Bound requests from the start of multipart parsing through the final response."""

    def __init__(self, app):
        self.app = app
        self.slots = anyio.CapacityLimiter(config.MAX_UPLOAD_REQUESTS)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "").removeprefix(scope.get("root_path", ""))
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        new_slot = method == "POST" and path in UPLOAD_PATHS
        if not new_slot and (method, path) not in STAGED_PATHS:
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        if new_slot:
            borrower = object()
            try:
                self.slots.acquire_on_behalf_of_nowait(borrower)
            except anyio.WouldBlock:
                await JSONResponse({"detail": "All upload request slots are in use. Try again shortly."},
                                   status_code=429, headers={"Retry-After": "5"})(scope, receive, send)
                return
            state["slot_release"] = partial(self.slots.release_on_behalf_of, borrower)
        try:
            await self.app(scope, receive, send)
        except BaseException:
            if rollback := state.pop("rollback_stage", None):
                with anyio.CancelScope(shield=True):
                    await rollback()
            raise
        finally:
            try:
                if job := state.pop("conversion_job", None):
                    with anyio.CancelScope(shield=True):
                        await anyio.to_thread.run_sync(job.close)
            finally:
                if reserved := state.pop("storage_release", None):
                    reserved()
                if release := state.pop("slot_release", None):
                    release()
