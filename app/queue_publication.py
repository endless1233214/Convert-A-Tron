"""Copy a fenced candidate onto the retained filesystem before committing visibility."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import anyio

from .queue_storage import private_file, sync_directory, verify_input
from .queue_store import QueueError


def copy_candidate(finished, kind: str, destination: Path, limit: int, fault=None) -> tuple[int, str]:
    with finished.verified_result(kind) as (source, size, digest):
        checkpoint = fault or (lambda _: None)
        checkpoint('output_validated')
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
            checkpoint('output_copied')
            os.fsync(writer.fileno())
        checkpoint('output_file_synced')
        verify_input(temporary, size, digest)
        if destination.exists() or destination.is_symlink():
            raise RuntimeError("Result target already exists")
        temporary.rename(destination)
        sync_directory(destination.parent)
        checkpoint('output_directory_synced')
        return size, digest


async def publish_candidate(store, job: str, key: str, finished, kind: str) -> None:
    with anyio.CancelScope(shield=True):
        destination, limit = await store.call(store.publication_target, job, key, finished.generation, critical=True)
        try:
            size, digest = await anyio.to_thread.run_sync(copy_candidate, finished, kind, destination, limit, store.fault)
            await store.call(store.commit_publication, job, key, finished, size, digest, critical=True)
        finally:
            await store.call(store.release_copy_claim, key, critical=True)
