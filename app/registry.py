"""The direct capability graph and the adapter descriptors used by UI/API/worker."""
from __future__ import annotations

import importlib
import shutil
from dataclasses import asdict, dataclass
from functools import cache
from importlib.util import find_spec
from typing import Literal

from .formats import AUDIO_OUTPUTS, FORMATS, INPUT_FORMATS, OUTPUT_ALIASES

Status = Literal["implemented", "verified", "experimental", "planned"]


@dataclass(frozen=True)
class Engine:
    id: str
    module: str
    commands: tuple[str, ...]
    packages: tuple[str, ...]
    identification: str
    limits: tuple[str, ...]
    validation: str
    status: Status = "verified"

    @property
    def available(self) -> bool:
        return engine_available(self)

    def load(self):
        return importlib.import_module(self.module)


@cache
def engine_available(engine: Engine) -> bool:
    return all(shutil.which(item) for item in engine.commands) and all(find_spec(item) for item in engine.packages)


ENGINES = {
    engine.id: engine for engine in (
        Engine("images.pillow", "app.adapters.image", (), ("PIL", "pillow_heif"),
               "Bounded signature and Pillow/HEIF header and dimensions", ("pixels", "worker_memory", "timeout", "output"),
               "Reopen output with the expected format and validate geometry."),
        Engine("media.ffmpeg", "app.adapters.media", ("ffmpeg", "ffprobe"), (),
               "Bounded container signature and isolated demuxer/stream probe", ("probe_bytes", "streams", "timeout", "worker_memory", "output"),
               "Probe the output container and require the intended audio/video stream."),
        Engine("office.libreoffice", "app.adapters.office", ("libreoffice",), ("olefile", "pypdf"),
               "Bounded ZIP package declarations or OLE directory streams", ("zip_metadata", "pdf_pages", "timeout", "worker_memory", "output"),
               "Parse the PDF result and enforce the page limit."),
        Engine("pdf.pypdf", "app.adapters.pdf", (), ("pypdf",),
               "PDF header and isolated page/encryption probing", ("pdf_pages", "timeout", "worker_memory", "output"),
               "Parse the PDF result and enforce the page limit."),
        Engine("pdf.poppler", "app.adapters.pdf", ("pdftoppm",), ("pypdf", "PIL"),
               "PDF header and isolated page/encryption probing", ("pdf_pages", "render_dimensions", "timeout", "worker_memory", "output"),
               "Validate each PNG and the final archive against the page and byte limits."),
    )
}

CATEGORY_ENGINE = {"Images": "images.pillow", "Audio": "media.ffmpeg", "Video": "media.ffmpeg", "Documents": "office.libreoffice"}
PDF_ENGINE = "pdf.pypdf"
EXTRA_MIME_TYPES = {
    "jpg": ("image/jpeg",), "wav": ("audio/wav", "audio/x-wav"), "mp3": ("audio/mpeg",),
    "m4a": ("audio/mp4", "audio/x-m4a"), "mov": ("video/quicktime",), "mkv": ("video/x-matroska",),
    "avi": ("video/x-msvideo",), "heic": ("image/heic", "image/heif"),
    "doc": ("application/msword",), "xls": ("application/vnd.ms-excel",),
    "ppt": ("application/vnd.ms-powerpoint",), "odt": ("application/vnd.oasis.opendocument.text",),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document",),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation",),
    "pdf": ("application/pdf",), "zip": ("application/zip",),
}


def mime_types(format_id: str) -> tuple[str, ...]:
    if format_id in EXTRA_MIME_TYPES:
        return EXTRA_MIME_TYPES[format_id]
    family = {"Images": "image", "Audio": "audio", "Video": "video"}[FORMATS[format_id].category]
    return (f"{family}/{format_id}",)


@dataclass(frozen=True)
class Edge:
    id: str
    source: str
    destination: str
    engine: str
    behavior: str
    fidelity: str
    requires: tuple[str, ...] = ()
    operation: str = "convert"
    options: tuple[str, ...] = ()
    status: Status = "verified"

    def usable(self, characteristics: dict) -> bool:
        return ENGINES[self.engine].available and all(characteristics.get(key) is True for key in self.requires)


def direct_edge(source: str, destination: str) -> Edge:
    category = FORMATS[source].category
    engine = CATEGORY_ENGINE[category]
    required = ()
    if category == "Images":
        behavior = "lossy" if destination in {"jpg", "webp", "gif"} else "transformation"
        fidelity = "Keeps one frame/page. Metadata, transparency, bit depth or colors may change."
    elif category == "Documents":
        behavior, fidelity = "rendering", "Produces a PDF; editable document structure and some layout may be lost."
    elif destination in AUDIO_OUTPUTS:
        required = ("has_audio",)
        behavior = "extraction" if category == "Video" else "lossy" if destination not in {"wav", "flac"} else "transformation"
        fidelity = "Keeps the first audio track. Video, other tracks, chapters and metadata are omitted; audio may be re-encoded."
    else:
        required = ("has_video",)
        behavior, fidelity = "lossy", "Re-encodes the first video track and optional first audio track; subtitles and other tracks are omitted."
    return Edge(f"{source}.to.{destination}", source, destination, engine, behavior, fidelity, required)


DIRECT_EDGES = tuple(direct_edge(spec.slug, out) for spec in FORMATS.values() for out in spec.outputs)
PDF_RENDER = Edge("pdf.render.png-zip", "pdf", "zip", "pdf.poppler", "rendering",
                  "Each page becomes a PNG. Searchable text, links, and forms are not preserved.",
                  operation="pdf-to-images")
STANDALONE_ENGINES = {"strip-metadata": "images.pillow", "merge-pdf": PDF_ENGINE, "pdf-to-images": PDF_RENDER.engine}
EDGES = (*DIRECT_EDGES, PDF_RENDER)
BY_PAIR = {(edge.source, edge.destination): edge for edge in EDGES}
INPUT_IDS = (*FORMATS, "pdf")


def canonical_output(value: str) -> str:
    value = value.strip().lower().removeprefix(".")
    return OUTPUT_ALIASES.get(value, value)


def options_for(format_id: str, characteristics: dict) -> list[Edge]:
    return [edge for edge in EDGES if edge.source == format_id and edge.usable(characteristics)]


def name_hint(extension: str) -> str | None:
    return "pdf" if extension == "pdf" else INPUT_FORMATS[extension].slug if extension in INPUT_FORMATS else None


def public_edge(edge: Edge) -> dict:
    return dict(asdict(edge), available=ENGINES[edge.engine].available)
