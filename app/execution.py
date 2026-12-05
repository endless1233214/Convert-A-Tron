from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import anyio
from fastapi import HTTPException, Request

from . import config
from .jobs import Job

logger = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parent.parent
WORKER_ENV = {
    "PATH", "LANG", "LC_ALL", "CONVERSION_TIMEOUT_SECONDS", "WORKER_MEMORY_MB",
    "MAX_OUTPUT_MB", "MAX_PDF_PAGES", "MAX_IMAGE_PIXELS", "REQUIRE_WORKER_ISOLATION",
}


async def run_worker(job: Job, operation: str, extension: str, output: str, options: dict | None = None) -> int:
    env = {key: os.environ[key] for key in WORKER_ENV if key in os.environ}
    env.update(HOME=str(job.path), TMPDIR=str(job.path), XDG_CONFIG_HOME=str(job.path / ".config"),
               XDG_CACHE_HOME=str(job.path / ".cache"), XDG_RUNTIME_DIR=str(job.path),
               SAL_USE_VCLPLUGIN="svp")
    with anyio.CancelScope(shield=True):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.worker", operation, str(job.path), extension, output, str(os.getpid()),
            json.dumps(options or {}, separators=(",", ":")),
            cwd=APP_ROOT, env=env, start_new_session=True, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            pass_fds=(job.lock,),
        )
    try:
        timeout = config.CONVERSION_TIMEOUT_SECONDS
        if operation == "identify":
            timeout = min(timeout, config.IDENTIFICATION_TIMEOUT_SECONDS)
        async with asyncio.timeout(timeout):
            return await process.wait()
    finally:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        with anyio.CancelScope(shield=True):
            await process.wait()


@asynccontextmanager
async def worker_slot(request: Request):
    workers = request.app.state.workers
    try:
        workers.acquire_nowait()
    except anyio.WouldBlock:
        raise HTTPException(429, "All conversion workers are in use. Try again shortly.",
                            headers={"Retry-After": "5"}) from None
    try:
        yield
    finally:
        workers.release()


async def convert_job(request: Request, job: Job, operation: str, extension: str, output: str,
                      *, borrowed: bool = False, options: dict | None = None) -> None:
    if not borrowed:
        async with worker_slot(request):
            await convert_job(request, job, operation, extension, output, borrowed=True, options=options)
        return
    disconnected = False
    code = None

    async def watch() -> None:
        nonlocal disconnected
        while not await request.is_disconnected():
            await anyio.sleep(0.25)
        disconnected = True
        tasks.cancel_scope.cancel()

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(watch)
        try:
            code = await run_worker(job, operation, extension, output, options)
        except TimeoutError:
            code = 124
        except OSError:
            code = 70
        finally:
            tasks.cancel_scope.cancel()

    if disconnected:
        raise HTTPException(400, "Upload connection closed")
    if code == 124 or code == -signal.SIGXCPU:
        raise HTTPException(504, "Conversion timed out")
    if code == 65 or code == -signal.SIGXFSZ:
        raise HTTPException(422, "The file could not be converted with the selected options and limits")
    if code == 73:
        raise HTTPException(507, "Temporary storage capacity reached")
    if code != 0:
        logger.error("Conversion worker failed (%s)", code)
        raise HTTPException(503, "Conversion worker unavailable")
