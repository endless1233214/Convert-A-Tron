"""Verify the shipped FFmpeg executables and record their shared objects."""
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

PREFIX = Path("/opt/ffmpeg")
SOURCE = PREFIX / "share/ffmpeg-source/ffmpeg-8.1.4.tar.xz"
SOURCE_SHA256 = "8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac"
LIBRARIES = re.compile(r"lib(?:avcodec|avformat|avutil|avfilter|avdevice|swscale|swresample)\.so")
report = {}
for name in ("ffmpeg", "ffprobe"):
    executable = Path(shutil.which(name)).resolve()
    assert executable == PREFIX / "bin" / name
    version = subprocess.check_output([name, "-version"], text=True)
    assert version.startswith(f"{name} version 8.1.4 ")
    dependencies = subprocess.check_output(["ldd", executable], text=True)
    assert "not found" not in dependencies
    libraries = {}
    for line in dependencies.splitlines():
        match = re.search(r"(\S+)\s+=>\s+(\S+)", line)
        if match and LIBRARIES.match(match[1]):
            path = Path(match[2]).resolve()
            assert path.parent == PREFIX / "lib", (name, path)
            libraries[match[1]] = str(path)
    assert {"libavcodec.so.62", "libavformat.so.62", "libavutil.so.60"} <= libraries.keys()
    report[name] = {"path": str(executable), "version": version.splitlines()[0], "libraries": libraries}

packages = subprocess.check_output(["dpkg-query", "-W", "-f", "${Package}\n"], text=True)
assert not any(re.fullmatch(r"ffmpeg|lib(avcodec|avformat|avutil|avfilter|avdevice|swscale|swresample)\d+", p)
               for p in packages.splitlines())
assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == SOURCE_SHA256
print(json.dumps(report, indent=2))
