from __future__ import annotations

from pathlib import Path
from pypdf import PdfReader
from .. import config
from .common import run

def office_to_pdf(source: Path, destination: Path) -> None:
    profile = destination.parent / "office-profile"
    user = profile / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
        '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
        '</item></oor:items>', encoding="utf-8",
    )
    if config.REQUIRE_WORKER_ISOLATION:
        from .office_kit import export_pdf
        export_pdf(source, destination, profile)
    else:
        run(["libreoffice", f"-env:UserInstallation={profile.as_uri()}", "--headless",
             "--nologo", "--nodefault", "--norestore", "--convert-to", "pdf", "--outdir",
             str(destination.parent), str(source)])
        source.with_suffix(".pdf").rename(destination)
    with destination.open("rb") as handle:
        if not 1 <= len(PdfReader(handle).pages) <= config.MAX_PDF_PAGES:
            raise ValueError("PDF page limit")

def convert(source: Path, destination: Path, input_format: str, output_format: str) -> None:
    office_to_pdf(source, destination)
