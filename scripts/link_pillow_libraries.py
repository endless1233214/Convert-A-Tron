"""Resolve Pillow's private ABI names to verified parser library builds."""

import base64
import csv
import hashlib
import re
import subprocess
from importlib.metadata import distribution
from pathlib import Path


def distro_library(package, floor, *sonames):
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", package], text=True)
    subprocess.run(["dpkg", "--compare-versions", version, "ge", floor], check=True)
    installed = subprocess.check_output(["dpkg-query", "-L", package], text=True).splitlines()
    for soname in sonames:
        target, = (Path(file) for file in installed if Path(file).name == soname)
        yield target.resolve(strict=True)


def main():
    decoder, common = distro_library("libbrotli1", "1.2.0-3ubuntu0.1", "libbrotlidec.so.1", "libbrotlicommon.so.1")
    png, = distro_library("libpng16-16t64", "1.6.57-1ubuntu0.1", "libpng16.so.16")
    openjpeg, = distro_library("libopenjp2-7", "2.5.4-1ubuntu0.2+cat2", "libopenjp2.so.7")
    freetype = Path("/opt/parser-libs/lib/libfreetype.so.6").resolve(strict=True)
    wheel = distribution("Pillow")
    record, = (Path(wheel.locate_file(file)) for file in wheel.files if file.name == "RECORD")
    with record.open(newline="") as stream:
        rows = list(csv.reader(stream))

    for library, wheel_suffix, target in (("libbrotlidec", r"1\..+", decoder), ("libbrotlicommon", r"1\..+", common),
                                          ("libpng16", r"16\..+", png), ("libfreetype", r"6\..+", freetype),
                                          ("libopenjp2", r"2\.5\.4", openjpeg)):
        row, = (row for row in rows if re.fullmatch(rf"pillow\.libs/{library}-[a-f0-9]+\.so\.{wheel_suffix}", row[0]))
        bundled = Path(wheel.locate_file(row[0]))
        if not bundled.is_file() or bundled.is_symlink():
            raise ValueError(f"Expected a regular wheel library: {bundled}")
        bundled.unlink()
        bundled.symlink_to(target)
        with target.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").digest()
        row[1:] = ["sha256=" + base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="), str(target.stat().st_size)]

    with record.open("w", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(rows)


if __name__ == "__main__":
    main()
