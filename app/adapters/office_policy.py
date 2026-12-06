"""Bounded structural policy for Office input and editable output."""
from __future__ import annotations

import posixpath
import re
import struct
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.parsers import expat
from zipfile import ZipFile

from ..config import MIB

MAX_DOCUMENT_XML = 8 * MIB
MAX_DOCUMENT_ELEMENTS = 300_000
MAX_UNPACKED_OFFICE = 256 * MIB
MAX_LEGACY_DOCUMENT = 32 * MIB
MAX_RTF_BYTES = 16 * MIB

ODF_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
ODF_MANIFEST = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"
OOXML_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
OOXML_RELATIONSHIPS = "http://schemas.openxmlformats.org/package/2006/relationships}"
XLINK = "http://www.w3.org/1999/xlink}"
ACTIVE_PARTS = {
    "activex", "basic", "customui", "customxml", "embeddings", "externallinks", "objectreplacements", "scripts",
}
ACTIVE_TAGS = {
    "applet", "activexcontrol", "connections", "database", "databinding", "dde-link", "dde-source", "ddelink", "ddeitems",
    "event-listener", "event-listeners", "externalbook", "externallink", "externalreference",
    "floating-frame", "form", "frame-set", "object", "object-ole", "olelink", "oleobject", "plugin",
    "script", "scripteventlistener",
}
ACTIVE_FIELD = re.compile(r"\b(?:ADDIN|CONTROL|DATA|DATABASE|DDE(?:AUTO)?|EMBED|INCLUDE(?:TEXT|PICTURE)?|IMPORT|LINK|MACROBUTTON|PRINT)\b", re.I)
ACTIVE_FUNCTION = re.compile(r"\b(?:DDE|WEBSERVICE|RTD|CALL|REGISTER(?:\.ID)?|STOCKHISTORY|HYPERLINK)\s*\(", re.I)
RTF_TOKEN = re.compile(rb"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|[^{}\\]+", re.S)
RTF_ACTIVE = {
    b"bin", b"field", b"file", b"filetbl", b"formfield", b"linkself", b"objdata", b"objlink",
    b"object", b"objautlink", b"template",
}


class UnsupportedOffice(ValueError):
    """Recognizable Office content outside the supported policy."""


def safe_hyperlink(target: str) -> bool:
    parsed = urlsplit(target)
    return parsed.scheme in {"https", "http", "mailto"} or target.startswith("#")


def internal_package_path(target: str) -> bool:
    decoded = unquote(target)
    return not (decoded.startswith(("/", "\\")) or "\\" in decoded or ":" in decoded
                or ".." in decoded.split("/"))


def path_is_active(name: str) -> bool:
    pieces = unquote(name).casefold().split("/")
    return bool(ACTIVE_PARTS.intersection(pieces) or any(
        part.startswith(("vba", "object ")) or part.endswith(".odb") or part in {"connections.xml", "script-lb.xml"}
        for part in pieces
    ))


def inspect_package(archive: ZipFile, *, odf: bool) -> tuple[dict[str, str], bool]:
    roots = {}
    linked_media = False
    elements = 0
    names = {item.filename for item in archive.infolist()}
    if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_OFFICE:
        raise UnsupportedOffice("Office package expands beyond its limit")
    for entry in archive.infolist():
        name = entry.filename
        if (not internal_package_path(name) or any(part in {".", ""} for part in name.rstrip("/").split("/"))
                or entry.compress_type not in {0, 8} or path_is_active(name)):
            raise UnsupportedOffice("Unsupported Office package part")
        if not name.lower().endswith((".xml", ".rels", ".vml", ".svg")):
            continue
        if entry.file_size > MAX_DOCUMENT_XML:
            raise UnsupportedOffice("Office XML part exceeds its limit")
        parser = expat.ParserCreate(namespace_separator="}")
        stack = []
        field = []
        field_length = 0
        in_scripts = False

        def reject_declaration(*_args):
            raise UnsupportedOffice("External or custom XML declarations")

        def start(tag, attrs):
            nonlocal elements, linked_media, in_scripts
            local = tag.rsplit("}", 1)[-1].casefold()
            if not stack:
                roots[name] = tag
            if odf and name == "content.xml" and stack == ["document-content", "body"]:
                if "content.xml#body" in roots:
                    raise ValueError("Ambiguous ODF document body")
                roots["content.xml#body"] = tag
            stack.append(local)
            elements += 1
            if elements > MAX_DOCUMENT_ELEMENTS or len(stack) > 96:
                raise UnsupportedOffice("Office XML structure exceeds its limit")
            if in_scripts or local in ACTIVE_TAGS:
                raise UnsupportedOffice("Active Office markup")
            if local == "scripts":
                if tag != ODF_OFFICE + "scripts" or not odf or attrs:
                    raise UnsupportedOffice("Active Office markup")
                in_scripts = True
            if name.endswith(".rels") and tag == OOXML_RELATIONSHIPS + "Relationship":
                relation = attrs.get("Type", "").rsplit("/", 1)[-1].casefold()
                target = attrs.get("Target", "")
                mode = attrs.get("TargetMode", "Internal")
                if relation in {"activexcontrol", "attachedtemplate", "customui", "externallink",
                                "oleobject", "package", "vbaproject", "vbadata"}:
                    raise UnsupportedOffice("Active Office relationship")
                if mode != "Internal" and (mode != "External" or relation != "hyperlink" or not safe_hyperlink(target)):
                    raise UnsupportedOffice("External Office resource")
                if mode == "Internal" and (":" in unquote(target) or "\\" in unquote(target)
                                           or target.startswith("//")):
                    raise UnsupportedOffice("Invalid internal Office relationship")
            if odf and (href := attrs.get(XLINK + "href")):
                # Internal package resources must name an actual member. Linked
                # ODF pictures may still be omitted by the existing PDF route.
                if not internal_package_path(href) or (not href.startswith("#") and posixpath.normpath(unquote(href)) not in names):
                    if local == "image":
                        linked_media = True
                    elif local != "a" or not safe_hyperlink(href):
                        raise UnsupportedOffice("External ODF resource")
            if name.casefold().endswith(".svg") and (
                local in {"animate", "animatemotion", "animatetransform", "foreignobject", "set", "style"}
                or any(attr.rsplit("}", 1)[-1].lower().startswith("on") for attr in attrs)
                or any(attr.rsplit("}", 1)[-1] == "href" and not value.startswith("#") for attr, value in attrs.items())
                or any("url(" in value.lower() and "url(#" not in value.lower() for value in attrs.values())
            ):
                raise UnsupportedOffice("Active SVG content")
            for attr, value in attrs.items():
                attribute = attr.rsplit("}", 1)[-1].casefold()
                if attribute == "formula" and (ACTIVE_FUNCTION.search(value) or re.search(r"\[\s*['\"]", value)):
                    raise UnsupportedOffice("External or executable spreadsheet formula")
                if attribute == "instr" and ACTIVE_FIELD.search(value):
                    raise UnsupportedOffice("Active document field")
                if attribute == "action" and value.lower().startswith(("ppaction://macro", "ppaction://program")):
                    raise UnsupportedOffice("Active presentation action")

        def text(value):
            nonlocal field_length
            if in_scripts and value.strip():
                raise UnsupportedOffice("Active ODF scripts")
            if stack and stack[-1] in {"instrtext", "f", "definedname"}:
                field_length += len(value)
                if field_length > 64 * 1024:
                    raise UnsupportedOffice("Office field exceeds its limit")
                field.append(value)

        def end(_tag):
            nonlocal field_length, in_scripts
            local = stack.pop()
            if local == "scripts":
                in_scripts = False
            if local in {"f", "definedname"}:
                formula = "".join(field)
                if ACTIVE_FUNCTION.search(formula) or re.search(r"\[\d+\]", formula):
                    raise UnsupportedOffice("External or executable spreadsheet formula")
                field.clear()
                field_length = 0

        parser.StartDoctypeDeclHandler = reject_declaration
        parser.ExternalEntityRefHandler = reject_declaration
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = text
        with archive.open(entry) as stream:
            while block := stream.read(64 * 1024):
                parser.Parse(block, False)
        parser.Parse(b"", True)
        if field and ACTIVE_FIELD.search("".join(field)):
            raise UnsupportedOffice("Active document field")
    return roots, linked_media


def inspect_rtf(path: Path) -> None:
    with path.open("rb") as source:
        data = source.read(MAX_RTF_BYTES + 1)
    if len(data) > MAX_RTF_BYTES:
        raise UnsupportedOffice("RTF exceeds its size limit")
    data = data.rstrip(b" \r\n\t")
    depth = count = position = 0
    for token in RTF_TOKEN.finditer(data):
        if token.start() != position:
            raise ValueError("Invalid RTF escape")
        position = token.end()
        word, _, _, _, brace = token.groups()
        if word and word.lower() in RTF_ACTIVE:
            raise UnsupportedOffice("Active or binary RTF destination")
        if brace:
            depth += 1 if brace == b"{" else -1
            if depth == 0 and position != len(data):
                raise ValueError("Trailing RTF data")
            if not 0 <= depth <= 96:
                raise UnsupportedOffice("RTF group depth exceeds its limit")
        count += 1
        if count > MAX_DOCUMENT_ELEMENTS:
            raise UnsupportedOffice("RTF structure exceeds its limit")
    if depth or position != len(data):
        raise ValueError("Invalid RTF structure")


def biff_records(data: bytes) -> Iterator[tuple[int, bytes]]:
    offset = 0
    while offset + 4 <= len(data):
        record, length = struct.unpack_from("<HH", data, offset)
        offset += 4
        if offset + length > len(data):
            raise ValueError("Incomplete BIFF record")
        yield record, data[offset:offset + length]
        offset += length
    if offset != len(data):
        raise ValueError("Incomplete BIFF header")


def inspect_workbook(data: bytes) -> str:
    records = biff_records(data)
    first, bof = next(records, (0, b""))
    if first != 0x0809 or not bof.startswith(b"\x00\x06\x05\x00"):
        return "unsupported"  # BIFF8 workbook globals
    for index, (record, payload) in enumerate(records):
        if index >= MAX_DOCUMENT_ELEMENTS:
            return "unsupported"
        if record == 0x002F:
            return "encrypted"  # FILEPASS
        if record == 0x0085 and len(payload) >= 6 and payload[5] in {1, 6}:
            return "unsupported"  # Excel 4 macro or Visual Basic module
        if record == 0x01AE and (len(payload) != 4 or payload[2:] != b"\x01\x04"):
            return "unsupported"  # SUPBOOK can otherwise identify add-ins or external books
        if record == 0x000A:
            return "identified"
    return "malformed"


# [MS-DOC] FibRgFcLcb97 indexes for the main/header/footnote/comment,
# endnote and textbox FLD tables, command customizations and ActiveX info.
WORD_FIELD_TABLES = (16, 17, 18, 19, 48, 57, 59)
WORD_ACTIVE_TABLES = (24, 85)
WORD_PASSIVE_FIELDS = {
    0x02, 0x03, 0x05, 0x07, 0x08, 0x0A, 0x0C, 0x0D,  # References, sequence and indexes
    0x0F, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19,  # Document properties
    0x1A, 0x1B, 0x1C, 0x1F, 0x20, 0x21, 0x25, 0x41, 0x42, 0x48,  # Counts, dates and pages
    0x34, 0x35, 0x36, 0x39, 0x40, 0x49, 0x55, 0x5A, 0x5C,  # Numbering, symbols and local metadata
}
PPT_ACTIVE_RECORDS = {
    0x0FC3, 0x0FCC, 0x0FCD, 0x0FCE, 0x0FCF, 0x1011,  # OLE objects and storage
    0x1005, 0x1006, 0x1007, 0x100D, 0x100E, 0x100F,  # Media containers
}


def inspect_word_fields(fib: bytes, table: bytes) -> None:
    words, = struct.unpack_from("<H", fib, 32)
    longs_at = 34 + words * 2
    longs, = struct.unpack_from("<H", fib, longs_at)
    count_at = longs_at + 2 + longs * 4
    count, = struct.unpack_from("<H", fib, count_at)
    if count < 93:
        raise ValueError("Incomplete Word FIB")
    for index in (*WORD_FIELD_TABLES, *WORD_ACTIVE_TABLES):
        start, length = struct.unpack_from("<II", fib, count_at + 2 + index * 8)
        if not length:
            continue
        if index in WORD_ACTIVE_TABLES:
            raise UnsupportedOffice("Word custom command or control")
        if start + length > len(table) or length < 4 or (length - 4) % 6:
            raise ValueError("Invalid Word field table")
        count_fields = (length - 4) // 6
        if count_fields > MAX_DOCUMENT_ELEMENTS:
            raise UnsupportedOffice("Word field structure exceeds its limit")
        fields_at = start + (count_fields + 1) * 4
        for offset in range(fields_at, start + length, 2):
            if table[offset] & 0x1F == 0x13 and table[offset + 1] not in WORD_PASSIVE_FIELDS:
                raise UnsupportedOffice("Unsupported Word field")


def inspect_presentation(data: bytes) -> None:
    # The main stream is a sequence of MS-PPT records. Embedded image data is
    # inside atom payloads and is not interpreted as a record header.
    offset = records = 0
    bounds = [len(data)]
    while bounds:
        end = bounds[-1]
        if offset == end:
            bounds.pop()
            continue
        if end - offset < 8:
            raise ValueError("Incomplete PowerPoint record")
        version, record, size = struct.unpack_from("<HHI", data, offset)
        offset += 8
        records += 1
        if offset + size > end:
            raise ValueError("Invalid PowerPoint record length")
        if records > MAX_DOCUMENT_ELEMENTS or len(bounds) > 96:
            raise UnsupportedOffice("PowerPoint structure exceeds its limit")
        if record in PPT_ACTIVE_RECORDS:
            raise UnsupportedOffice("Active PowerPoint record")
        # Ordinary PPT exports can include an empty VBAInfoAtom.
        if record == 0x0400 and (size != 12 or struct.unpack_from("<II", data, offset) != (0, 0)):
            raise UnsupportedOffice("PowerPoint VBA project")
        if record == 0x0FF3 and (size != 16 or data[offset + 8] not in {0, 3, 7}):
            raise UnsupportedOffice("Unsupported PowerPoint interactive action")
        if version & 15 == 15:
            bounds.append(offset + size)
        else:
            offset += size
