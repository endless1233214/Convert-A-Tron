"""Verify the shipped FFmpeg executables and record their shared objects."""
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

PREFIX = Path("/opt/ffmpeg")
SOURCE = PREFIX / "share/ffmpeg-source/ffmpeg-9.1.tar.xz"
SOURCE_SHA256 = "1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
LIBRARIES = re.compile(r"lib(?:avcodec|avformat|avutil|avfilter|avdevice|swscale|swresample)\.so")
report = {"source_sha256": SOURCE_SHA256}
for name in ("ffmpeg", "ffprobe"):
    executable = Path(shutil.which(name)).resolve()
    assert executable == PREFIX / "bin" / name
    version = subprocess.check_output([name, "-version"], text=True)
    assert version.startswith(f"{name} version 9.1 ")
    dependencies = subprocess.check_output(["ldd", executable], text=True)
    assert "not found" not in dependencies
    libraries = {}
    for line in dependencies.splitlines():
        match = re.search(r"(\S+)\s+=>\s+(\S+)", line)
        if match and LIBRARIES.match(match[1]):
            path = Path(match[2]).resolve()
            assert path.parent == PREFIX / "lib", (name, path)
            libraries[match[1]] = str(path)
    assert {"libavcodec.so.63", "libavformat.so.63", "libavutil.so.61"} <= libraries.keys()
    report[name] = {"path": str(executable), "version": version.splitlines()[0], "libraries": libraries}

packages = subprocess.check_output(["dpkg-query", "-W", "-f", "${Package}\n"], text=True)
assert not any(re.fullmatch(r"ffmpeg|lib(avcodec|avformat|avutil|avfilter|avdevice|swscale|swresample)\d+", p)
               for p in packages.splitlines())
assert hashlib.sha256(SOURCE.read_bytes()).hexdigest() == SOURCE_SHA256
print(json.dumps(report, indent=2))
