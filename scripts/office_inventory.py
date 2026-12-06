"""Read the exact image's LibreOffice filter registry and parser packages."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from app.office_formats import OFFICE_FORMATS, PDF_FILTERS

NAME = "{http://openoffice.org/2001/registry}name"
REGISTRY = Path("/usr/lib/libreoffice/share/registry")
PACKAGE_PREFIXES = (
    "libreoffice-", "libexpat", "libxml2", "libxslt", "liborcus", "libwps", "libwpg",
    "libwpd", "libcdr", "libetonyek", "libmspub", "libodfgen", "librevenge", "libvisio",
    "libe-book", "libmwaw", "libstaroffice", "libpng", "libtiff", "libjpeg", "libfreetype", "zlib1g",
)


def inventory() -> dict:
    filters = {}
    for path in sorted(REGISTRY.glob("*.xcd")):
        for group in ET.parse(path).iter("node"):
            if group.get(NAME) != "Filters":
                continue
            for node in group.findall("node"):
                flags = node.findtext(f"prop[@{NAME}='Flags']/value", default="").split()
                if "IMPORT" in flags or "EXPORT" in flags:
                    filters[node.attrib[NAME]] = {
                        "import": "IMPORT" in flags,
                        "export": "EXPORT" in flags,
                        "type": node.findtext(f"prop[@{NAME}='Type']/value", default=""),
                        "registry": path.name,
                    }
    for spec in OFFICE_FORMATS.values():
        entry = filters.get(spec.filter, {})
        if not entry.get("import") or not entry.get("export"):
            raise ValueError(f"Required editable filter unavailable: {spec.filter}")
    for name in PDF_FILTERS.values():
        if not filters.get(name, {}).get("export"):
            raise ValueError(f"Required PDF filter unavailable: {name}")
    fields = "$" + "{Package}\t$" + "{Version}\n"
    packages = dict(line.split("\t", 1) for line in subprocess.check_output(
        ["dpkg-query", "-W", "-f=" + fields], text=True,
    ).splitlines() if line.startswith(PACKAGE_PREFIXES))
    return {
        "machine": platform.machine(),
        "revision": os.getenv("CANDIDATE_REVISION"),
        "editable": {kind: spec.filter for kind, spec in OFFICE_FORMATS.items()},
        "pdf": PDF_FILTERS,
        "filters": filters,
        "packages": packages,
    }


if __name__ == "__main__":
    print(json.dumps(inventory(), sort_keys=True, indent=2))
