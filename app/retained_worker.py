"""Adapter entry point for the retained-input supervisor and qualification."""
import errno
from pathlib import Path


def run(workspace: Path, source: Path, operation: str, input_format: str, output_format: str) -> int:
    from . import config
    from .converters import run_operation

    if not config.REQUIRE_WORKER_ISOLATION or operation not in {"identify", "convert", "pdf-to-images"}:
        raise RuntimeError("Unsupported retained-input operation")
    try:
        run_operation(operation, workspace, input_format, output_format, retained=source)
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT, errno.EFBIG):
            return 73
        raise
    return 0
