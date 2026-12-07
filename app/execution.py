from __future__ import annotations

import asyncio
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
from .supervision import GRACE_SECONDS, REAP_SECONDS, START_SECONDS, Outcome

logger = logging.getLogger(__name__)
APP_ROOT = Path(__file__).resolve().parent.parent
WORKER_ENV = {
    "PATH", "LANG", "LC_ALL", "CONVERSION_TIMEOUT_SECONDS", "WORKER_MEMORY_MB",
    "MAX_OUTPUT_MB", "MAX_PDF_PAGES", "MAX_IMAGE_PIXELS", "REQUIRE_WORKER_ISOLATION",
}


async def run_worker(job: Job, operation: str, extension: str, output: str) -> int:
    env = {key: os.environ[key] for key in WORKER_ENV if key in os.environ}
    env.update(HOME=str(job.path), TMPDIR=str(job.path), XDG_CONFIG_HOME=str(job.path / ".config"),
               XDG_CACHE_HOME=str(job.path / ".cache"), XDG_RUNTIME_DIR=str(job.path),
               SAL_USE_VCLPLUGIN="svp")
    interrupted = False
    with anyio.CancelScope(shield=True):
        spawn = asyncio.create_task(asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.supervision", str(os.getpid()), str(job.lock),
            str(config.CONVERSION_TIMEOUT_SECONDS), operation, str(job.path), extension, output,
            cwd=APP_ROOT, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            pass_fds=(job.lock,),
        ))
        try:
            process = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            interrupted = True
            process = await asyncio.shield(spawn)
    grace = START_SECONDS + GRACE_SECONDS + REAP_SECONDS + 2

    async def acknowledgement() -> int:
        ack = await process.stdout.read()
        status = await process.wait()
        if status in tuple(Outcome) and status != Outcome.UNCERTAIN and ack == bytes([status]):
            return status
        raise RuntimeError("Conversion supervisor did not acknowledge descendant reaping")

    receipt = asyncio.create_task(acknowledgement())
    try:
        if interrupted:
            raise asyncio.CancelledError
        with anyio.move_on_after(config.CONVERSION_TIMEOUT_SECONDS + grace) as deadline:
            result = await asyncio.shield(receipt)
        if deadline.cancel_called:
            raise RuntimeError("Conversion supervisor exceeded its teardown deadline")
        return result
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            with suppress(ConnectionError, RuntimeError):
                process.stdin.write(b"C")
            try:
                with anyio.fail_after(grace):
                    await asyncio.shield(receipt)
            except Exception:
                logger.critical("Unconfirmed cancellation teardown. Exiting the container service")
                os._exit(70)
        raise
    except (OSError, RuntimeError):
        logger.critical("Unconfirmed converter teardown. Exiting the container service")
        os._exit(70)
    finally:
        process.stdin.close()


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


async def convert_job(request: Request, job: Job, operation: str, extension: str, output: str) -> None:
    async with worker_slot(request):
        await run_conversion(request, job, operation, extension, output)


async def run_conversion(request: Request, job: Job, operation: str, extension: str, output: str) -> None:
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
            code = await run_worker(job, operation, extension, output)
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
