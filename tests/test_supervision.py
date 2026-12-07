from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from app.supervision import Outcome

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux subreaper qualification")

LAUNCHER = """
import os
import sys
import time
from pathlib import Path
from app import supervision

path = Path(sys.argv[1])
behavior = sys.argv[2]

def canary(parent, ready, lock, operation, directory, extension, output):
    os.setsid()
    os.close(0)
    os.close(1)
    os.write(ready, b'R')
    os.close(ready)
    child = os.fork()
    if child == 0:
        time.sleep(20)
        os._exit(0)
    (directory / 'child').write_text(str(child))
    if behavior == 'success':
        os._exit(0)
    if behavior == 'failure':
        os._exit(65)
    time.sleep(20)

supervision.worker = canary
result = supervision.launch(os.getppid(), -1, 0.6 if behavior == 'timeout' else 5, '', path, '', '')
os.write(1, bytes([result]))
sys.exit(result)
"""


@pytest.mark.parametrize("behavior,expected", [("success", Outcome.SUCCESS), ("failure", Outcome.FAILURE),
                                                 ("timeout", Outcome.TIMEOUT), ("cancel", Outcome.CANCELLED),
                                                 ("parent-lost", Outcome.FAILURE)])
def test_subreaper_acknowledges_only_after_descendant_exit(tmp_path, behavior, expected):
    with subprocess.Popen([sys.executable, "-c", LAUNCHER, str(tmp_path), behavior],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        child = tmp_path / "child"
        until = time.monotonic() + 3
        while not child.exists() and time.monotonic() < until:
            time.sleep(0.01)
        if behavior == "cancel":
            process.stdin.write(b"C")
            process.stdin.flush()
        if behavior in {"cancel", "parent-lost"}:
            process.stdin.close()
        assert process.wait(timeout=8) == expected
        assert process.stdout.read() == bytes([expected])
        pid = int(child.read_text())
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
