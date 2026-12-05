"""Copy a fenced candidate onto the retained filesystem before committing visibility."""
from __future__ import annotations

import hashlib
import os
import sqlite3
from contextlib import suppress
from pathlib import Path

import anyio

from .queue_storage import private_file, sync_directory, verify_input
from .queue_store import QueueError


def copy_candidate(finished, kind: str, destination: Path, limit: int) -> tuple[int, str]:
    with finished.verified_result(kind) as (source, size, digest):
        if size > limit:
            raise QueueError(507, "Result exceeds its destination reservation")
        temporary = destination.with_suffix(".partial")
        copied = hashlib.sha256()
        with os.fdopen(private_file(temporary), "wb") as writer:
            remaining = size
            while remaining:
                chunk = os.read(source, min(remaining, 128 * 1024))
                if not chunk:
                    raise RuntimeError("Candidate changed during publication")
                writer.write(chunk)
                copied.update(chunk)
                remaining -= len(chunk)
            if copied.hexdigest() != digest:
                raise RuntimeError("Candidate digest changed during publication")
            writer.flush()
            os.fchmod(writer.fileno(), 0o400)
            os.fsync(writer.fileno())
        verify_input(temporary, size, digest)
        if destination.exists() or destination.is_symlink():
            raise RuntimeError("Result target already exists")
        temporary.rename(destination)
        sync_directory(destination.parent)
        return size, digest


async def publish_candidate(store, job: str, key: str, finished, kind: str) -> None:
    with anyio.CancelScope(shield=True):
        destination, limit = await store.call(store.publication_target, job, key)
        try:
            size, digest = await anyio.to_thread.run_sync(copy_candidate, finished, kind, destination, limit)
            await store.call(store.commit_publication, job, key, finished, size, digest, critical=True)
        except (OSError, RuntimeError, QueueError, sqlite3.Error):
            # A lost lifetime or unavailable ledger keeps the liabilities for authorized recovery.
            with suppress(OSError, RuntimeError, QueueError, sqlite3.Error):
                await store.call(store.abandon_publication, job, key, finished, critical=True)
            raise
        finally:
            await store.call(store.release_copy_claim, key, critical=True)
