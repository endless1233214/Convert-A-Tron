"""Worker-only content routing. Filename and client MIME never choose a parser."""
from __future__ import annotations

import struct
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from .office_policy import (MAX_LEGACY_DOCUMENT, ODF_MANIFEST, ODF_OFFICE, OOXML_RELATIONSHIPS, OOXML_TYPES,
                            UnsupportedOffice, inspect_package, inspect_presentation, inspect_rtf,
                            inspect_word_fields, inspect_workbook)

from .. import config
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
        if any(entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED} for entry in entries):
            return result("unsupported", container="zip")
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


def identify(path: Path) -> dict:
    with path.open("rb") as stream:
        head = stream.read(SIGNATURE_BYTES)
    try:
        if head.startswith(ZIP_MAGIC):
            return probe_zip(path)
        if head.startswith(OLE_MAGIC):
            return probe_ole(path)
        if office_signature(head, "rtf"):
            inspect_rtf(path)
            return result("identified", "rtf", container="rtf")
        if head.startswith(b"{\\rtf"):
            return result("unsupported", "rtf", container="rtf")
    except (MemoryError, RecursionError, UnsupportedOffice):
        return result("unsupported")
    except Exception:
        return result("malformed")
    return result("unknown")
