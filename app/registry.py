"""The direct capability graph and the adapter descriptors used by UI/API/worker."""
from __future__ import annotations

import importlib
import shutil
from dataclasses import asdict, dataclass
from functools import cache
from importlib.util import find_spec
from typing import Literal

from . import config
from .archive_formats import ARCHIVES, archive_settings, validate_archive_options
from .formats import AUDIO_OUTPUTS, FORMATS, INPUT_FORMATS, OUTPUT_ALIASES

from .image_formats import ADVANCED_IMAGES, heic_geometry_allowed
from .media_formats import LOSSLESS_AUDIO, MEDIA
from .media_options import media_option_names, media_settings, validate_media_options
from .office_formats import OFFICE_FORMATS
from .image_options import SEQUENCE_FIDELITY, can_preserve_sequence, image_fidelity, image_options, validate_options

Status = Literal["implemented", "experimental", "planned"]


@dataclass(frozen=True)
class Engine:
    id: str
    module: str
    commands: tuple[str, ...]
    packages: tuple[str, ...]
    identification: str
    limits: tuple[str, ...]
    validation: str
    status: Status = "implemented"

    @property
    def available(self) -> bool:
        return engine_available(self)

    def load(self):
        return importlib.import_module(self.module)


@cache
def engine_available(engine: Engine) -> bool:
    if engine.id == "archives.python" and not config.REQUIRE_WORKER_ISOLATION:
        return False
    return all(shutil.which(item) for item in engine.commands) and all(find_spec(item) for item in engine.packages)


ENGINES = {
    engine.id: engine for engine in (
        Engine("images.pillow", "app.adapters.image", (), ("PIL", "pillow_heif"),
               "Bounded signature and Pillow/HEIF header and dimensions", ("pixels", "sequence_pixels", "sequence_frame_memory", "worker_memory", "timeout", "output"),
               "Reopen output with the expected format and validate geometry."),
        Engine("media.ffmpeg", "app.adapters.media", ("ffmpeg", "ffprobe"), (),
               "Bounded container signature and isolated demuxer/stream probe", ("probe_bytes", "streams", "timeout", "worker_memory", "output"),
               "Validate the output container, selected codecs, track counts and encoding characteristics."),
        Engine("office.libreoffice", "app.adapters.office", ("libreoffice",), ("olefile", "pypdf"),
               "Bounded OOXML/ODF, RTF and OLE document inspection",
               ("office_package", "pdf_pages", "timeout", "worker_memory", "output"),
               "Recheck editable document structure and content policy, or parse PDF and enforce its page limit."),
        Engine("archives.python", "app.adapters.archives", (), ("zlib", "bz2", "lzma"),
               "Bounded ZIP directory or TAR structure and compressed prefix",
               ("archive_members", "archive_metadata", "expanded_bytes", "compression_ratio", "worker_memory", "timeout", "output"),
               "Reopen with bounded decoding and compare member names, types, lengths, hashes and normalized metadata."),
        Engine("pdf.pypdf", "app.adapters.pdf", (), ("pypdf",),
               "PDF header and isolated page/encryption probing", ("pdf_pages", "timeout", "worker_memory", "output"),
               "Parse the PDF result and enforce the page limit."),
        Engine("pdf.poppler", "app.adapters.pdf", ("pdftoppm",), ("pypdf", "PIL"),
               "PDF header and isolated page/encryption probing", ("pdf_pages", "render_dimensions", "timeout", "worker_memory", "output"),
               "Validate each PNG and the final archive against the page and byte limits."),
    )
}

CATEGORY_ENGINE = {"Images": "images.pillow", "Audio": "media.ffmpeg", "Video": "media.ffmpeg", "Documents": "office.libreoffice",
                   "Archives": "archives.python"}
PDF_ENGINE = "pdf.pypdf"
EXTRA_MIME_TYPES = {
    **{kind: (profile.mime,) for kind, profile in MEDIA.items()},
    **{kind: (spec.mime,) for kind, spec in ADVANCED_IMAGES.items()},
    "jpg": ("image/jpeg",), "wav": ("audio/wav", "audio/x-wav"), "mp3": ("audio/mpeg",),
    "m4a": ("audio/mp4", "audio/x-m4a"), "mov": ("video/quicktime",), "mkv": ("video/x-matroska",),
    "avi": ("video/x-msvideo",), "heic": ("image/heic", "image/heif"),
    **{kind: (spec.mime,) for kind, spec in OFFICE_FORMATS.items()},
    "pdf": ("application/pdf",),
    **{kind: (spec.mime,) for kind, spec in ARCHIVES.items()},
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
    status: Status = "implemented"

    def validate_options(self, options: dict, characteristics: dict) -> dict:
        if self.engine == "media.ffmpeg":
            return validate_media_options(self.destination, options, characteristics)
        if self.engine == "archives.python":
            return validate_archive_options(self.destination, options)
        return validate_options(self.options, options, characteristics)

    def usable(self, characteristics: dict) -> bool:
        if self.destination == "heic" and not heic_geometry_allowed(characteristics.get("width"),
                                                                    characteristics.get("height")):
            return False
        if self.destination in OFFICE_FORMATS and characteristics.get("linked_media"):
            return False
        return self.available and all(characteristics.get(key) is True for key in self.requires)

    @property
    def available(self) -> bool:
        return ENGINES[self.engine].available and codecs_available(self.source, self.destination)


@cache
def codecs_available(source: str, destination: str) -> bool:
    codecs = {ADVANCED_IMAGES[kind].codec for kind in (source, destination) if kind in ADVANCED_IMAGES} - {None}
    standard = {"jpg": "jpg", "png": "zlib", "webp": "webp"}
    codecs.update(standard[kind] for kind in (source, destination) if kind in standard)
    if codecs:
        from PIL import features
        if not all(features.check(codec) for codec in codecs):
            return False
    if destination == "heic":
        from pillow_heif import libheif_info
        return bool(libheif_info().get("HEIF"))
    return True


def direct_edge(source: str, destination: str) -> Edge:
    category = FORMATS[source].category
    engine = CATEGORY_ENGINE[category]
    required = ()
    if category == "Images":
        behavior, fidelity = image_fidelity(source, destination)
        return Edge(f"{source}.to.{destination}", source, destination, engine, behavior, fidelity,
                    options=image_options(source, destination))
    elif category == "Archives":
        behavior = "recompression" if ARCHIVES[source].stream else "repacking"
        fidelity = ("Keeps the decoded bytes and discards compression metadata." if ARCHIVES[source].stream else
                    "Keeps safe paths, regular files and empty directories. Resets timestamps and permissions.")
        return Edge(f"{source}.to.{destination}", source, destination, engine, behavior, fidelity,
                    options=tuple(archive_settings(destination)))
    elif category == "Documents":
        if destination == "pdf":
            behavior, fidelity = "rendering", "Produces a PDF; editable document structure and some layout may be lost."
        else:
            behavior, fidelity = "transformation", "Keeps supported content editable. Layout, formatting and features can change."
            if "rtf" in {source, destination}:
                fidelity += " Heading outline levels can be flattened."
    elif destination in AUDIO_OUTPUTS:
        required = ("has_audio",)
        behavior = "extraction" if category == "Video" else "lossy" if MEDIA[destination].audio[0] not in LOSSLESS_AUDIO else "transformation"
        fidelity = "Re-encodes the first or selected audio track. Video, other tracks, chapters and source metadata are discarded."
    else:
        required = ("has_video",)
        behavior, fidelity = "lossy", "Re-encodes the first or selected video and audio tracks. Subtitles, other tracks, attachments, chapters and source metadata are discarded."
    settings = media_option_names(destination) if engine == "media.ffmpeg" else ()
    return Edge(f"{source}.to.{destination}", source, destination, engine, behavior, fidelity, required, options=settings)


DIRECT_EDGES = tuple(direct_edge(spec.slug, out) for spec in FORMATS.values() for out in spec.outputs)
PDF_RENDER = Edge("pdf.render.png-zip", "pdf", "zip", "pdf.poppler", "rendering",
                  "Each page becomes a PNG. Searchable text, links, and forms are not preserved.",
                  operation="pdf-to-images")
STANDALONE_ENGINES = {"strip-metadata": "images.pillow", "merge-pdf": PDF_ENGINE, "pdf-to-images": PDF_RENDER.engine}
EDGES = (*DIRECT_EDGES, PDF_RENDER)
BY_PAIR = {(edge.source, edge.destination): edge for edge in EDGES}
EDGES_BY_ID = {edge.id: edge for edge in EDGES}
INPUT_IDS = (*FORMATS, "pdf")


def canonical_output(value: str) -> str:
    value = value.strip().lower().removeprefix(".")
    return OUTPUT_ALIASES.get(value, value)


def options_for(format_id: str, characteristics: dict) -> list[Edge]:
    return [edge for edge in EDGES if edge.source == format_id and edge.usable(characteristics)]


def available_outputs(format_id: str) -> tuple[str, ...]:
    return tuple(edge.destination for edge in DIRECT_EDGES if edge.source == format_id and edge.available)


def name_hint(extension: str) -> str | None:
    return "pdf" if extension == "pdf" else INPUT_FORMATS[extension].slug if extension in INPUT_FORMATS else None


def public_edge(edge: Edge, characteristics: dict | None = None) -> dict:
    data = dict(asdict(edge), available=edge.available)
    if characteristics is not None and not can_preserve_sequence(characteristics):
        data["options"] = tuple(option for option in edge.options if option != "preserve_sequence")
    if "preserve_sequence" in data["options"]:
        data["sequence_fidelity"] = SEQUENCE_FIDELITY[edge.source, edge.destination]
    if edge.engine == "archives.python":
        data["archive_settings"] = archive_settings(edge.destination)
    if edge.engine == "media.ffmpeg":
        settings = media_settings(edge.destination, characteristics)
        choices = {codec: media_settings(edge.destination, characteristics, {"audio_codec": codec})
                   for codec in MEDIA[edge.destination].audio} if "audio_codec" in settings else {}
        data["options"] = tuple(dict.fromkeys((*settings, *(key for fields in choices.values() for key in fields))))
        data["media_settings"] = settings
        if choices:
            data["media_audio_settings"] = choices
    return data
