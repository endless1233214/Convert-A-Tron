from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

from .isolation import configure_worker, protect_worker_lifetime


def main() -> int:
    operation, directory, extension, output, parent = sys.argv[1:]
    protect_worker_lifetime(int(parent))
    return run_job(operation, Path(directory), extension, output)


def run_job(operation: str, job: Path, extension: str, output: str) -> int:
    if operation not in {"convert", "merge-pdf", "strip-metadata"}:
        return 65
    try:
        configure_worker(job)
    except (OSError, RuntimeError, ValueError):
        return 70

    # Import parsers only after the worker limits and seccomp policy are active.
    from .converters import run_operation

    try:
        run_operation(operation, job, extension, output)
    except OSError as exc:
        return 73 if exc.errno in {errno.ENOSPC, errno.EDQUOT} else 65
    except Exception:
        return 65
    from .office_formats import OFFICE_FORMATS

    if operation == "convert" and extension in OFFICE_FORMATS:
        # The validated result is already on disk. A one-shot Office worker has
        # no reusable state; do not run the native process-global exit hooks.
        os._exit(0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
