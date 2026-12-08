"""Bounded structural policy for Office input and editable output."""
from __future__ import annotations

import posixpath
import re
import struct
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
ODF_CONFIG = "urn:oasis:names:tc:opendocument:xmlns:config:1.0}"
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
            if not entry.is_dir():
                with archive.open(entry) as stream:
                    if name.casefold().endswith(".pdf") or b"%PDF-" in stream.read(1024):
                        raise UnsupportedOffice("Embedded PDF is unavailable in this maintenance build")
            continue
        if entry.file_size > MAX_DOCUMENT_XML:
            raise UnsupportedOffice("Office XML part exceeds its limit")
        parser = expat.ParserCreate(namespace_separator="}")
        stack = []
        field = []
        field_length = 0
        in_scripts = False
        in_embedded_database_setting = False

        def reject_declaration(*_args):
            raise UnsupportedOffice("External or custom XML declarations")

        def start(tag, attrs):
            nonlocal elements, linked_media, in_scripts, in_embedded_database_setting
            if in_embedded_database_setting:
                raise UnsupportedOffice("Embedded ODF databases are unsupported")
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
            if odf and tag == ODF_CONFIG + "config-item" and attrs.get(ODF_CONFIG + "name") == "EmbeddedDatabaseName":
                # Writer emits an empty setting for documents with no embedded database.
                in_embedded_database_setting = True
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
            if in_embedded_database_setting and value:
                raise UnsupportedOffice("Embedded ODF databases are unsupported")
            if in_scripts and value.strip():
                raise UnsupportedOffice("Active ODF scripts")
            if stack and stack[-1] in {"instrtext", "f", "definedname"}:
                field_length += len(value)
                if field_length > 64 * 1024:
                    raise UnsupportedOffice("Office field exceeds its limit")
                field.append(value)

        def end(_tag):
            nonlocal field_length, in_scripts, in_embedded_database_setting
            in_embedded_database_setting = False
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


# MS-XLS Formula, Rgce and Ftab. Permit local references, scalar
# literals, operators and a small set of built-in functions.
BIFF_SCALARS = {0x1C: 1, 0x1D: 1, 0x1E: 2, 0x1F: 8}
BIFF_REFERENCES = {0x24: 4, 0x25: 8}
BIFF_FIXED_FUNCTIONS = {24, 25, 26, 27, 34, 35, 38, 63, 65, 66, 67, 68}
BIFF_VARIABLE_FUNCTIONS = {4, 5, 6, 7, 8, 9, 36, 37}
BIFF_UNQUALIFIED_RECORDS = {
    0x0018,  # Defined names
    0x0021, 0x0221, 0x0236, 0x04BC,  # Array, table and shared formulas
    0x01B0, 0x01B1, 0x0879, 0x087A, 0x087B,  # Conditional formula rules
    0x01B2, 0x01BE,  # Data validation
    0x0206, 0x0406,  # Pre-BIFF8 formula records
}


def inspect_cell_formula(payload: bytes) -> bool:
    if len(payload) < 22:
        raise ValueError("Incomplete BIFF cell formula")
    length, = struct.unpack_from("<H", payload, 20)
    if not length or length + 22 != len(payload):
        return False
    offset = 22
    while offset < len(payload):
        tag = payload[offset]
        offset += 1
        if 0x03 <= tag <= 0x16:
            continue
        if tag in BIFF_SCALARS:
            offset += BIFF_SCALARS[tag]
            continue
        if 0x20 <= tag <= 0x7F:
            token = (tag & 0x1F) | 0x20
            if token in BIFF_REFERENCES:
                offset += BIFF_REFERENCES[token]
                continue
            if token == 0x21 and offset + 2 <= len(payload):
                function, = struct.unpack_from("<H", payload, offset)
                if function in BIFF_FIXED_FUNCTIONS:
                    offset += 2
                    continue
            if token == 0x22 and offset + 3 <= len(payload):
                function, = struct.unpack_from("<H", payload, offset + 1)
                if function in BIFF_VARIABLE_FUNCTIONS:
                    offset += 3
                    continue
        return False
    return offset == len(payload)


def inspect_workbook(data: bytes) -> str:
    offset = count = 0
    kind = None
    sheet_offsets = set()
    globals_end = 0
    while offset < len(data):
        if kind is None and globals_end and not sheet_offsets:
            # Some OLE Workbook streams end with zero padding.
            return "malformed" if any(memoryview(data)[offset:]) else "identified"
        if offset + 4 > len(data):
            return "malformed"
        record, length = struct.unpack_from("<HH", data, offset)
        end = offset + 4 + length
        if end > len(data):
            return "malformed"
        count += 1
        if count > MAX_DOCUMENT_ELEMENTS:
            return "unsupported"
        payload = data[offset + 4:end]
        if kind is None:
            if record != 0x0809 or len(payload) < 4 or payload[:2] != b"\x00\x06":
                return "unsupported"
            kind = int.from_bytes(payload[2:4], "little")
            if not globals_end:
                if offset or kind != 5:
                    return "unsupported"
            elif kind != 0x10 or offset not in sheet_offsets:
                return "unsupported"
            else:
                sheet_offsets.remove(offset)
        elif record == 0x0809:
            return "unsupported"
        elif record == 0x000A:
            if length:
                return "malformed"
            if kind == 5:
                if not sheet_offsets or min(sheet_offsets) < end:
                    return "malformed"
                globals_end = end
            kind = None
        elif record == 0x002F:
            return "encrypted"
        elif record == 0x0085:
            if kind != 5 or len(payload) < 8 or payload[5] != 0:
                return "unsupported"
            sheet_offset, = struct.unpack_from("<I", payload)
            if sheet_offset in sheet_offsets or sheet_offset >= len(data):
                return "malformed"
            sheet_offsets.add(sheet_offset)
        elif record == 0x01AE and (kind != 5 or len(payload) != 4 or payload[2:] != b"\x01\x04"):
            return "unsupported"
        elif record in BIFF_UNQUALIFIED_RECORDS:
            return "unsupported"
        elif record == 0x0006 and (kind != 0x10 or not inspect_cell_formula(payload)):
            return "unsupported"
        offset = end
    return "identified" if globals_end and kind is None and not sheet_offsets else "malformed"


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
