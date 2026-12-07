"""Use Ubuntu's security-fixed Brotli ABI for the Pillow wheel's private names."""

import base64
import csv
import hashlib
import re
import subprocess
from importlib.metadata import distribution
from pathlib import Path


def main():
    package = "libbrotli1"
    version = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", package], text=True)
    subprocess.run(["dpkg", "--compare-versions", version, "ge", "1.2.0-3ubuntu0.1"], check=True)
    installed = subprocess.check_output(["dpkg-query", "-L", package], text=True).splitlines()
    wheel = distribution("Pillow")
    record, = (Path(wheel.locate_file(file)) for file in wheel.files if file.name == "RECORD")
    with record.open(newline="") as stream:
        rows = list(csv.reader(stream))

    for library in ("libbrotlidec", "libbrotlicommon"):
        row, = (row for row in rows if re.fullmatch(rf"pillow\.libs/{library}-[a-f0-9]+\.so\.1\..+", row[0]))
        target, = (Path(file) for file in installed if Path(file).name == f"{library}.so.1")
        target = target.resolve(strict=True)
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
