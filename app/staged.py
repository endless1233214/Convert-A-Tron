"""In-process leases for one-use, owner-bound staged uploads."""
from __future__ import annotations

import hmac
import hashlib
import os
import stat
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

import anyio
from fastapi import HTTPException, Request

from . import config
from .jobs import Job
from .storage import Storage, planned_bytes

COOKIE = "cat_owner_"
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43}")


def owner_cookie(token: str) -> str:
    return COOKIE + hashlib.sha256(token.encode("ascii")).hexdigest()[:24]


@dataclass(frozen=True)
class Lease:
    job: Job
    owner: str
    release: Callable[[], None]
    bytes: int
    reserved: int
    expires: float
    stem: str
    detected: dict
    warning: str | None

    async def close(self) -> None:
        try:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(self.job.close)
        finally:
            self.release()


class StagedUploads:
    """Staged files occupy storage admission, never a worker or an intake slot."""

    def __init__(self, storage: Storage):
        self.storage = storage
        self.leases: dict[str, Lease] = {}

    def create(self, request: Request, job: Job, stem: str, detected: dict, warning: str | None) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        owner = secrets.token_urlsafe(32)
        state = request.scope["state"]
        assert state["conversion_job"] is job
        info = os.stat("input-0.upload", dir_fd=job.lock, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise HTTPException(503, "Invalid staged input")
        size = info.st_size
        if (len(self.leases) >= config.MAX_STAGED_UPLOADS
                or sum(item.bytes for item in self.leases.values()) + size > config.MAX_STAGED_MB * config.MIB):
            raise HTTPException(429, "Stored upload capacity is in use. Retry after an upload expires.",
                                headers={"Retry-After": "5"})
        reserved = planned_bytes(size, conversion=False) if self.storage.active else 0
        self.storage.resize(state.get("storage_bytes", 0), reserved)
        state.pop("storage_release", None)
        lease = Lease(job, owner, lambda: self.storage.resize(reserved, 0), size, reserved,
                      time.monotonic() + config.STAGED_UPLOAD_TTL_SECONDS,
                      stem, detected, warning)
        self.leases[token] = lease
        del state["conversion_job"]

        async def rollback():
            if self.leases.pop(token, None) is lease:
                await lease.close()

        state["rollback_stage"] = rollback
        return token, owner

    def authorized(self, request: Request, form_token: str | None = None) -> tuple[str, Lease]:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if form_token is not None:
            token = form_token
        valid = (form_token is not None or scheme.lower() == "bearer") and CREDENTIAL.fullmatch(token)
        owner = request.cookies.get(owner_cookie(token), "") if valid else ""
        lease = self.leases.get(token) if valid else None
        if (lease is None or not CREDENTIAL.fullmatch(owner) or not hmac.compare_digest(owner, lease.owner)
                or lease.expires <= time.monotonic()):
            raise HTTPException(404, "Upload session not found or expired")
        return token, lease

    def claim(self, request: Request, token: str, *, conversion: bool = False) -> Lease:
        # No await between ownership validation, consuming the token, and
        # transferring cleanup back to the response middleware.
        lease = self.leases[token]
        reserved = planned_bytes(lease.bytes) if conversion and self.storage.active else lease.reserved
        self.storage.resize(lease.reserved, reserved)
        del self.leases[token]
        state = request.scope["state"]
        state["conversion_job"] = lease.job
        state["storage_release"] = lambda: self.storage.resize(reserved, 0)
        return lease

    async def sweep(self, *, all_leases: bool = False) -> None:
        now = time.monotonic()
        tokens = [token for token, lease in self.leases.items() if all_leases or lease.expires <= now]
        for token in tokens:
            if lease := self.leases.pop(token, None):
                await lease.close()

    async def periodic(self) -> None:
        while True:
            await anyio.sleep(1)
            await self.sweep()
