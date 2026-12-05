"""Explicit queue transport. Forwarded headers are validated by QueueBoundary."""
from __future__ import annotations

import os

import uvicorn

from .queue_api import configure_transport


def main() -> None:
    if os.getenv("QUEUE_MODE") not in {"disk", "tmpfs"}:
        raise RuntimeError("Select the opt-in queue mode")
    configure_transport()
    uvicorn.run("app.main:app", host=os.getenv("QUEUE_LISTEN_HOST", "127.0.0.1"),
                port=int(os.getenv("QUEUE_LISTEN_PORT", "8080")), workers=1,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
