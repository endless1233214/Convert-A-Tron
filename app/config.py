from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Convert-A-Tron"
MIB = 1024 ** 2


def positive_int(name: str, default: int) -> int:
    value = int(os.getenv(name) or default)
    if value < 1:
        raise ValueError(f"{name} must be positive")
    return value


MAX_UPLOAD_MB = positive_int("MAX_UPLOAD_MB", 500)
MAX_REQUEST_MB = positive_int("MAX_REQUEST_MB", MAX_UPLOAD_MB + 12)
MAX_FILES = positive_int("MAX_FILES", 8)
MAX_CONCURRENT_JOBS = positive_int("MAX_CONCURRENT_JOBS", 1)
MAX_UPLOAD_REQUESTS = positive_int("MAX_UPLOAD_REQUESTS", MAX_CONCURRENT_JOBS)
MAX_STAGED_UPLOADS = positive_int("MAX_STAGED_UPLOADS", 2)
MAX_STAGED_MB = positive_int("MAX_STAGED_MB", MAX_UPLOAD_MB * MAX_STAGED_UPLOADS)
SCRATCH_MODE = os.getenv("SCRATCH_MODE", "legacy")
DISK_BUDGET_MB = positive_int("DISK_BUDGET_MB", 4096)
DISK_MOUNT_LIMIT_MB = positive_int("DISK_MOUNT_LIMIT_MB", 8192)
WORKSPACE_MARGIN_MB = positive_int("WORKSPACE_MARGIN_MB", 32)
UPLOAD_TIMEOUT_SECONDS = positive_int("UPLOAD_TIMEOUT_SECONDS", 300)
CONVERSION_TIMEOUT_SECONDS = positive_int("CONVERSION_TIMEOUT_SECONDS", 180)
IDENTIFICATION_TIMEOUT_SECONDS = positive_int("IDENTIFICATION_TIMEOUT_SECONDS", 15)
WORKER_MEMORY_MB = positive_int("WORKER_MEMORY_MB", 1536)
MAX_OUTPUT_MB = positive_int("MAX_OUTPUT_MB", 512)
MAX_PDF_PAGES = positive_int("MAX_PDF_PAGES", 50)
MAX_IMAGE_PIXELS = positive_int("MAX_IMAGE_PIXELS", 40_000_000)
JOB_TTL_MINUTES = positive_int("JOB_TTL_MINUTES", 60)
JOB_SWEEP_SECONDS = positive_int("JOB_SWEEP_SECONDS", 60)
STAGED_UPLOAD_TTL_SECONDS = min(positive_int("STAGED_UPLOAD_TTL_SECONDS", 120), JOB_TTL_MINUTES * 60)
REQUIRE_WORKER_ISOLATION = sys.prefix == "/opt/venv" or os.getenv("REQUIRE_WORKER_ISOLATION") == "1"
DATA_DIR = Path(os.getenv("DATA_DIR", "/data" if Path("/data").exists() else "data")).resolve()
JOBS_DIR = DATA_DIR / "jobs"
