from __future__ import annotations

import sys
from pathlib import Path

from .isolation import configure_worker


def main() -> int:
    operation, directory, extension, output = sys.argv[1:]
    job = Path(directory)
    try:
        configure_worker()
    except (OSError, RuntimeError, ValueError):
        return 70

    # Import parsers only after the worker limits and seccomp policy are active.
    from .converters import run_operation

    try:
        run_operation(operation, job, extension, output)
    except Exception:
        return 65
    return 0


if __name__ == "__main__":
    sys.exit(main())
