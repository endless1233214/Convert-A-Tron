import os
import time
from pathlib import Path

from app.isolation import configure_worker
from app.adapters.office import office_to_pdf

while not Path("/data/start").exists():
    time.sleep(0.1)
job = Path("/data/job")
job.mkdir()
(job / "hello.txt").write_text("Benign Office runtime qualification.")
os.environ.update(HOME=str(job), TMPDIR=str(job), XDG_CONFIG_HOME=str(job / ".config"),
                  XDG_CACHE_HOME=str(job / ".cache"), XDG_RUNTIME_DIR=str(job), SAL_USE_VCLPLUGIN="svp")
configure_worker(job)
office_to_pdf(job / "hello.txt", job / "result.pdf")
assert (job / "result.pdf").read_bytes().startswith(b"%PDF-")
print("PASS isolated LibreOfficeKit export without shared scratch IPC", flush=True)
