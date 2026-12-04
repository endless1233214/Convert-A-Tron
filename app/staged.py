"""In-process leases for one-use, owner-bound staged uploads."""
from __future__ import annotations

import hmac
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

import anyio
from fastapi import HTTPException, Request

from . import config
from .jobs import Job

COOKIE = "convertatron_stage_owner"
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class Lease:
    job: Job
    owner: str
    release: Callable[[], None]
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
    """The lease borrows the job slot across requests; ownership is single-writer."""

    def __init__(self):
        self.leases: dict[str, Lease] = {}

    def create(self, request: Request, job: Job, stem: str, detected: dict, warning: str | None) -> tuple[str, str]:
        token = secrets.token_urlsafe(32)
        owner = request.cookies.get(COOKIE, "")
        if not CREDENTIAL.fullmatch(owner):
            owner = secrets.token_urlsafe(32)
        state = request.scope["state"]
        assert state["conversion_job"] is job
        lease = Lease(job, owner, state["slot_release"], time.monotonic() + config.STAGED_UPLOAD_TTL_SECONDS,
                      stem, detected, warning)
        self.leases[token] = lease
        del state["conversion_job"], state["slot_release"]

        async def rollback():
            if self.leases.pop(token, None) is lease:
                await lease.close()

        state["rollback_stage"] = rollback
        return token, owner

    def authorized(self, request: Request) -> tuple[str, Lease]:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        owner = request.cookies.get(COOKIE, "")
        lease = self.leases.get(token) if scheme.lower() == "bearer" and CREDENTIAL.fullmatch(token) else None
        if (lease is None or not CREDENTIAL.fullmatch(owner) or not hmac.compare_digest(owner, lease.owner)
                or lease.expires <= time.monotonic()):
            raise HTTPException(404, "Upload session not found or expired")
        return token, lease

    def claim(self, request: Request, token: str) -> Lease:
        # No await between ownership validation, consuming the token, and
        # transferring cleanup back to the response middleware.
        lease = self.leases.pop(token)
        state = request.scope["state"]
        state["conversion_job"] = lease.job
        state["slot_release"] = lease.release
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
