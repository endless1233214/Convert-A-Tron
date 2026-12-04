from __future__ import annotations

import zipfile
from pathlib import Path
from pypdf import PdfReader, PdfWriter
from .. import config
from .common import run

MAX_RENDER_DIMENSION = 1800

def merge_pdfs(sources: list[Path], destination: Path) -> None:
    writer = PdfWriter()
    with_sources = []
    try:
        for source in sources:
            handle = source.open("rb")
            with_sources.append(handle)
            reader = PdfReader(handle)
            if len(writer.pages) + len(reader.pages) > config.MAX_PDF_PAGES:
                raise ValueError("PDF page limit")
            for page in reader.pages:
                writer.add_page(page)
        with destination.open("xb") as output:
            writer.write(output)
    finally:
        for handle in with_sources:
            handle.close()


def render_pdf(source: Path, destination: Path) -> None:
    with source.open("rb") as handle:
        count = len(PdfReader(handle).pages)
    if not 1 <= count <= config.MAX_PDF_PAGES:
        raise ValueError("PDF page limit")
    run(["pdftoppm", "-png", "-scale-to", str(MAX_RENDER_DIMENSION), "-l", str(count),
         str(source), str(destination.parent / "page")])
    pages = sorted(destination.parent.glob("page-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    if len(pages) != count or sum(page.stat().st_size for page in pages) > config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Unexpected PDF rendering output")
    with zipfile.ZipFile(destination, "x") as archive:
        from .identification import probe_image
        for page in pages:
            probe_image(page, "png")
            archive.write(page, page.name)
