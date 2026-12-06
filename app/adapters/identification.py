"""Worker-only content routing. Filename and client MIME never choose a parser."""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .office_policy import (MAX_LEGACY_DOCUMENT, ODF_MANIFEST, ODF_OFFICE, OOXML_RELATIONSHIPS, OOXML_TYPES,
                            UnsupportedOffice, inspect_package, inspect_presentation, inspect_rtf,
                            inspect_word_fields, inspect_workbook)

from .. import config
from ..image_formats import advanced_signature, iso_brands, tga_header
from ..office_formats import OFFICE_FORMATS, OLE_MAGIC, OOXML_MIME, ZIP_MAGIC, office_signature

SIGNATURE_BYTES = 8192
MAX_ZIP_ENTRIES = 2048
MAX_ZIP_DIRECTORY = 2 * config.MIB
MAX_PACKAGE_TAGS = 256 * 1024
OFFICE_PARTS = {spec.part: kind for kind, spec in OFFICE_FORMATS.items() if spec.container == "ooxml"}
ODF_TYPES = {spec.mime.encode(): kind for kind, spec in OFFICE_FORMATS.items() if spec.container == "odf"}
OOXML_DOCUMENT_RELATIONS = {
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument",
}
LEGACY_STREAMS = {"worddocument": "doc", "workbook": "xls", "book": "xls", "powerpoint document": "ppt"}
ACTIVE_OLE = {"macros", "vba", "_vba_project", "_vba_project_cur", "objectpool", "mbd", "drmcontent",
              "olepres000", "ole10native", "ocxname"}

def result(status: str, format_id: str | None = None, **characteristics) -> dict:
    return {"status": status, "format": format_id, "characteristics": characteristics}


def image_signature(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if head.startswith((b"II*\0", b"MM\0*", b"II+\0", b"MM\0+")):
        return "tiff"
    if head.startswith(b"BM"):
        return "bmp"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and iso_brands(head) & {b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"}:
        if not iso_brands(head) & {b"avif", b"avis"}:
            return "heic"
    return None


def probe_image(path: Path, format_id: str) -> dict:
    from .image import frame_count, open_image
    with open_image(path, format_id) as image:
        width, height = image.size
        extra = {"default_image": True} if format_id == "png" and image.info.get("default_image") else {}
        frames = frame_count(image, format_id)
        return result("identified", format_id, width=width, height=height,
                      animated=frames > 1, frames=frames, **extra)


def probe_pdf(path: Path) -> dict:
    from pypdf import PdfReader
    with path.open("rb") as file:
        document = PdfReader(file)
        if document.is_encrypted:
            return result("encrypted", "pdf")
        pages = len(document.pages)
        if not 1 <= pages <= config.MAX_PDF_PAGES:
            return result("unsupported", "pdf", limit="pdf_pages")
        return result("identified", "pdf", pages=pages)


def validate_zip_directory(path: Path) -> int:
    size = path.stat().st_size
    with path.open("rb") as file:
        file.seek(max(0, size - 65557))
        tail = file.read(65557)
    index = tail.rfind(b"PK\x05\x06")
    if index < 0 or len(tail) - index < 22:
        raise ValueError("Missing ZIP directory")
    _, disk, directory_disk, disk_count, count, directory_size, offset, comment = struct.unpack_from("<4s4H2IH", tail, index)
    end = size - len(tail) + index
    if (disk or directory_disk or disk_count != count or count > MAX_ZIP_ENTRIES
            or directory_size > MAX_ZIP_DIRECTORY or offset + directory_size != end
            or index + 22 + comment != len(tail)):
        raise ValueError("ZIP directory exceeds supported bounds")
    return count


def read_package(archive: zipfile.ZipFile, entry: str, cap: int = MAX_PACKAGE_TAGS) -> bytes:
    info = archive.getinfo(entry)
    if info.file_size > cap:
        raise ValueError("Package metadata exceeds its limit")
    with archive.open(info) as stream:
        value = stream.read(cap + 1)
    if len(value) > cap:
        raise ValueError("Package metadata exceeds its limit")
    return value


def xml_package(archive: zipfile.ZipFile, entry: str):
    metadata = read_package(archive, entry)
    # Package declarations never need an embedded DTD or custom entities.
    if b"\0" in metadata or b"<!DOCTYPE" in metadata.upper() or b"<!ENTITY" in metadata.upper():
        raise ValueError("Unexpected XML declaration")
    return ElementTree.fromstring(metadata)


def probe_zip(path: Path) -> dict:
    count = validate_zip_directory(path)
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if len(entries) != count:
            return result("malformed", container="zip")
        if len({name.casefold() for name in names}) != len(entries):
            return result("ambiguous", container="zip")
        if any(entry.flag_bits & 1 for entry in entries):
            return result("encrypted", container="zip")
        candidates = set(OFFICE_PARTS).intersection(names)
        odf_kind = ODF_TYPES.get(read_package(archive, "mimetype", 128)) if "mimetype" in names else None
        if len(candidates) + bool(odf_kind) > 1:
            return result("ambiguous", container="zip")
        if candidates:
            part = candidates.pop()
            kind = OFFICE_PARTS[part]
            if "[Content_Types].xml" not in names or "_rels/.rels" not in names:
                return result("malformed", kind, container="zip")
            types = xml_package(archive, "[Content_Types].xml")
            if types.tag != OOXML_TYPES + "Types":
                return result("malformed", kind, container="zip")
            declarations = [node.get("ContentType") for node in types
                            if node.tag == OOXML_TYPES + "Override" and node.get("PartName") == "/" + part]
            if declarations != [OFFICE_FORMATS[kind].mime + ".main+xml"] or any(
                marker in node.get("ContentType", "").lower()
                for node in types for marker in ("macroenabled", "vbaproject", "activex", "oleobject")
            ):
                return result("unsupported", kind, container="zip")
            directory = xml_package(archive, "_rels/.rels")
            targets = [node.get("Target", "").lstrip("/") for node in directory
                       if node.get("Type") in OOXML_DOCUMENT_RELATIONS
                       and node.get("TargetMode", "Internal") == "Internal"]
            if directory.tag != "{" + OOXML_RELATIONSHIPS + "Relationships" or targets != [part]:
                return result("malformed", kind, container="zip")
            roots, _ = inspect_package(archive, odf=False)
            namespace, _, root = roots[part].partition("}")
            expected_namespace = OFFICE_FORMATS[kind].mime.removeprefix(OOXML_MIME).split(".")[0]
            if (root != OFFICE_FORMATS[kind].root or namespace not in {
                f"http://schemas.openxmlformats.org/{expected_namespace}/2006/main",
                f"http://purl.oclc.org/ooxml/{expected_namespace}/main",
            }):
                return result("malformed", kind, container="zip")
            return result("identified", kind, container="zip")
        if odf_kind:
            if "META-INF/manifest.xml" not in names or "content.xml" not in names:
                return result("malformed", odf_kind, container="zip")
            manifest = xml_package(archive, "META-INF/manifest.xml")
            if any(node.tag == ODF_MANIFEST + "encryption-data" for node in manifest.iter()):
                return result("encrypted", odf_kind, container="zip")
            if any(node.get(ODF_MANIFEST + "media-type") == "application/vnd.oasis.opendocument.database"
                   for node in manifest):
                return result("unsupported", odf_kind, container="zip")
            mime = [node.get(ODF_MANIFEST + "media-type") for node in manifest
                    if node.tag == ODF_MANIFEST + "file-entry" and node.get(ODF_MANIFEST + "full-path") == "/"]
            if manifest.tag != ODF_MANIFEST + "manifest" or mime != [OFFICE_FORMATS[odf_kind].mime]:
                return result("malformed", odf_kind, container="zip")
            roots, linked = inspect_package(archive, odf=True)
            if (roots["content.xml"] != ODF_OFFICE + "document-content"
                    or roots.get("content.xml#body") != ODF_OFFICE + OFFICE_FORMATS[odf_kind].family):
                return result("malformed", odf_kind, container="zip")
            return result("identified", odf_kind, container="zip", **({"linked_media": True} if linked else {}))
    return result("unsupported", container="zip")


def probe_ole(path: Path) -> dict:
    import olefile

    if path.stat().st_size > MAX_LEGACY_DOCUMENT:
        return result("unsupported", container="ole")
    with olefile.OleFileIO(str(path), raise_defects=olefile.DEFECT_INCORRECT) as container:
        if len(container.direntries) > 4096:
            return result("unsupported", container="ole")
        entries = container.listdir(streams=True, storages=True)
        streams = {item[0].casefold(): item[0] for item in entries if len(item) == 1}
        if {"encryptedpackage", "encryptioninfo", "encryptedsummary"} & streams.keys():
            return result("encrypted", container="ole")
        candidates = streams.keys() & LEGACY_STREAMS.keys()
        if len(candidates) > 1:
            return result("ambiguous", container="ole")
        if not candidates:
            return result("unsupported", container="ole")
        stream = next(iter(candidates))
        kind = LEGACY_STREAMS[stream]
        if any(part.casefold().lstrip("\x01\x02\x03\x05") in ACTIVE_OLE
               for entry in entries for part in entry):
            return result("unsupported", kind, container="ole")
        if container.get_size(streams[stream]) > MAX_LEGACY_DOCUMENT:
            return result("unsupported", kind, container="ole")
        with container.openstream(streams[stream]) as content:
            if kind == "doc":
                header = content.read(1024)
                if len(header) < 32 or header[:2] != b"\xec\xa5":
                    return result("malformed", kind, container="ole")
                flags = int.from_bytes(header[10:12], "little")
                if flags & 0x8100:
                    return result("encrypted", kind, container="ole")
                table = "1table" if flags & 0x0200 else "0table"
                if int.from_bytes(header[2:4], "little") not in {0xC1, 0xD9, 0x101, 0x10C, 0x112} or table not in streams:
                    return result("unsupported", kind, container="ole")
                if container.get_size(streams[table]) > MAX_LEGACY_DOCUMENT:
                    return result("unsupported", kind, container="ole")
                with container.openstream(streams[table]) as fields:
                    inspect_word_fields(header, fields.read())
            elif kind == "xls":
                return result(inspect_workbook(content.read()), kind, container="ole")
            elif "current user" not in streams:
                return result("malformed", kind, container="ole")
            else:
                if container.get_size(streams["current user"]) > 4096:
                    return result("unsupported", kind, container="ole")
                with container.openstream(streams["current user"]) as current_user:
                    header = current_user.read(16)
                if len(header) < 16 or header[2:4] != b"\xf6\x0f":
                    return result("malformed", kind, container="ole")
                if header[12:16] == b"\xdf\xc4\xd1\xf3":
                    return result("encrypted", kind, container="ole")
                if header[12:16] != b"\x5f\xc0\x91\xe3":
                    return result("unsupported", kind, container="ole")
                inspect_presentation(content.read())
        return result("identified", kind, container="ole")


def media_signature(head: bytes) -> tuple[str, str] | None:
    if head.startswith(b"RIFF"):
        return {b"AVI ": ("avi", "avi"), b"WAVE": ("wav", "wav")}.get(head[8:12])
    if head.startswith(b"OggS"):
        return "ogg", "ogg"
    if head.startswith(b"fLaC"):
        return "flac", "flac"
    if head.startswith(b"ID3"):
        return "tagged-audio", "mp3,aac,flac"
    if len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:
        return ("mp3", "mp3") if head[1] & 6 else ("aac", "aac")
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        # Only inspect the bounded EBML header, never arbitrary strings in the tracks.
        from .media import ebml_doc_type
        return (kind, "matroska,webm") if (kind := ebml_doc_type(head)) else None
    if head[4:8] == b"ftyp":
        brands = iso_brands(head)
        if brands & {b"avif", b"avis", b"mif1", b"msf1"}:
            return None
        return ("mov" if head[8:12] == b"qt  " else "m4a" if head[8:11] == b"M4A" else "mp4"), "mov"
    return None


def probe_media(path: Path, kind: str, demuxers: str) -> dict:
    if not shutil.which("ffprobe"):
        return result("unavailable")
    command = ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
               "-format_whitelist", demuxers, "-max_streams", "32", "-max_alloc", str(128 * config.MIB),
               "-probesize", str(2 * config.MIB), "-analyzeduration", "2000000",
               "-show_entries", "stream=codec_type,codec_name:stream_disposition=attached_pic:format=format_name",
               "-of", "json", str(path)]
    output = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True)
    if len(output.stdout) > 64 * 1024:
        raise ValueError("Probe result exceeds its limit")
    probe = json.loads(output.stdout)
    streams = probe.get("streams", [])
    audio = [row["codec_name"] for row in streams if row.get("codec_type") == "audio" and "codec_name" in row]
    video = [row["codec_name"] for row in streams if row.get("codec_type") == "video" and "codec_name" in row
             and not row.get("disposition", {}).get("attached_pic")]
    if kind == "tagged-audio":
        kind = probe.get("format", {}).get("format_name")
        if kind not in {"mp3", "aac", "flac"}:
            return result("unsupported")
    if kind == "mp4" and audio and not video:
        kind = "m4a"
    if not audio and not video:
        return result("unsupported", kind)
    if kind in {"mp3", "aac", "flac", "wav", "ogg", "m4a"} and video:
        return result("unsupported", kind)
    return result("identified", kind, container=demuxers.split(",")[0], has_audio=bool(audio), has_video=bool(video),
                  audio_codecs=audio, video_codecs=video)


def identify(path: Path) -> dict:
    with path.open("rb") as stream:
        head = stream.read(SIGNATURE_BYTES)
    try:
        if kind := image_signature(head) or advanced_signature(head):
            if kind == "ico" and not 1 <= int.from_bytes(head[4:6], "little") <= 64:
                return result("unsupported", kind)
            return probe_image(path, kind)
        if head.startswith(ZIP_MAGIC):
            return probe_zip(path)
        if head.startswith(OLE_MAGIC):
            return probe_ole(path)
        if office_signature(head, "rtf"):
            inspect_rtf(path)
            return result("identified", "rtf", container="rtf")
        if head.startswith(b"{\\rtf"):
            return result("unsupported", "rtf", container="rtf")
        if b"%PDF-" in head[:1024]:
            return probe_pdf(path)
        if match := media_signature(head):
            return probe_media(path, *match)
        if tga_header(head):
            return probe_image(path, "tga")
    except (MemoryError, RecursionError, UnsupportedOffice):
        return result("unsupported")
    except Exception:
        # Library errors describe untrusted content and paths. Return only a fixed status.
        return result("malformed")
    return result("unknown")
