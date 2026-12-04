import os
import subprocess
import time
from pathlib import Path

from app.isolation import configure_worker

while not Path("/data/start").exists():
    time.sleep(0.1)
job = Path("/data/job")
job.mkdir()
(job / "hello.txt").write_text("Benign Office runtime qualification.")
os.environ.update(HOME=str(job), TMPDIR=str(job), XDG_CONFIG_HOME=str(job / ".config"),
                  XDG_CACHE_HOME=str(job / ".cache"), XDG_RUNTIME_DIR=str(job), SAL_USE_VCLPLUGIN="svp")
configure_worker(job)
for binary in ("/usr/bin/libreoffice", "/usr/lib/libreoffice/program/soffice.bin"):
    result = subprocess.run([binary, f"-env:UserInstallation={job.as_uri()}/profile", "--headless",
                             "--convert-to", "pdf", "--outdir", str(job), str(job / "hello.txt")],
                            text=True, capture_output=True)
    print(binary, result.returncode, result.stdout[-2000:], result.stderr[-2000:], list(job.iterdir()), flush=True)
