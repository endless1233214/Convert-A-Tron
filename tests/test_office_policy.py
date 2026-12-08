from __future__ import annotations

import io
import struct
import zipfile

import pytest

from app.adapters.identification import identify
from app.adapters.office_policy import MAX_DOCUMENT_ELEMENTS, MAX_DOCUMENT_XML, inspect_workbook
from app.office_formats import OFFICE_FORMATS
from app.registry import BY_PAIR, options_for
from office_fixtures import office_seed


def identify_bytes(tmp_path, data):
    path = tmp_path / "deliberately-misleading.jpg"
    path.write_bytes(data)
    return identify(path)


def rewrite(data, **parts):
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as original, zipfile.ZipFile(
        buffer, "w", zipfile.ZIP_DEFLATED,
    ) as changed:
        for part in original.namelist():
            if part not in parts:
                changed.writestr(part, original.read(part))
        for part, value in parts.items():
            changed.writestr(part, value)
    return buffer.getvalue()


@pytest.mark.parametrize("kind", ["odt", "ods", "odp"])
def test_odf_identifies_by_package_and_body(tmp_path, kind):
    data = office_seed(kind)
    assert identify_bytes(tmp_path, data)["format"] == kind
    assert identify_bytes(tmp_path, rewrite(data, mimetype=OFFICE_FORMATS["odt" if kind != "odt" else "ods"].mime))[
        "status"
    ] == "malformed"


def test_rtf_and_unstructured_text_have_distinct_status(tmp_path):
    assert identify_bytes(tmp_path, br"{\rtf1\ansi Plain \u233? text.}")["format"] == "rtf"
    assert identify_bytes(tmp_path, br"{\rtf1\ansi Missing closing group")["status"] == "malformed"
    assert identify_bytes(tmp_path, br"{\rtf1\ansi {\object placeholder}}")["status"] == "unsupported"
    assert identify_bytes(tmp_path, br"{\rtf2 Future version}")["status"] == "unsupported"
    assert identify_bytes(tmp_path, b"one,two\nthree,four\n")["status"] == "unknown"


def test_encrypted_odf_manifest(tmp_path):
    payload = office_seed("ods")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        manifest = archive.read("META-INF/manifest.xml")
    manifest = manifest.replace(
        b'manifest:media-type="text/xml"/>',
        b'manifest:media-type="text/xml"><manifest:encryption-data/></manifest:file-entry>',
    )
    detected = identify_bytes(tmp_path, rewrite(payload, **{"META-INF/manifest.xml": manifest}))
    assert detected["status"] == "encrypted" and detected["format"] == "ods"


def test_office_package_rejects_active_parts_and_enforces_xml_bounds(tmp_path):
    for extra_parts in (
        {"Scripts/content.xml": "<root/>"},
        {"customXml/item1.xml": "<root/>"},
        {"EmbeddedDatabase.odb": b"placeholder"},
        {"huge.xml": b"<root>" + b" " * MAX_DOCUMENT_XML + b"</root>"},
        {"busy.xml": b"<root>" + b"<x/>" * MAX_DOCUMENT_ELEMENTS + b"</root>"},
        {"custom.xml": b"<!DOCTYPE root><root/>"},
    ):
        assert identify_bytes(tmp_path, office_seed("odt", extra_parts=extra_parts))["status"] == "unsupported"


def test_odf_rejects_embedded_database_setting(tmp_path):
    settings = (
        '<office:document-settings xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:cfg="urn:oasis:names:tc:opendocument:xmlns:config:1.0">'
        '<office:settings><cfg:config-item-set cfg:name="ooo:configuration-settings">'
        '<cfg:config-item cfg:name="PrinterName" cfg:type="string">Sample</cfg:config-item>'
        '</cfg:config-item-set></office:settings></office:document-settings>'
    )
    assert identify_bytes(tmp_path, office_seed("odt", extra_parts={"settings.xml": settings}))["status"] == "identified"
    settings = settings.replace('cfg:name="PrinterName"', 'cfg:name="EmbeddedDatabaseName"')
    assert identify_bytes(tmp_path, office_seed("odt", extra_parts={"settings.xml": settings}))["status"] == "unsupported"
    empty = settings.replace(">Sample</cfg:config-item>", "/>")
    assert identify_bytes(tmp_path, office_seed("odt", extra_parts={"settings.xml": empty}))["status"] == "identified"


def test_linked_picture_leaves_only_pdf_route(tmp_path, monkeypatch):
    monkeypatch.setattr("app.registry.engine_available", lambda _: True)
    data = office_seed("odt", extra=(
        '<text:p><draw:frame><draw:image xlink:href="https://example.invalid/image.png"/>'
        '</draw:frame></text:p>'
    ))
    result = identify_bytes(tmp_path, data)
    assert result["status"] == "identified"
    assert result["characteristics"]["linked_media"] is True
    assert [edge.destination for edge in options_for("odt", result["characteristics"])] == ["pdf"]
    assert ("odt", "ods") not in BY_PAIR and ("pdf", "docx") not in BY_PAIR


@pytest.mark.parametrize("kind", ["docx", "xlsx", "pptx"])
def test_ooxml_declarations_and_external_relationships(tmp_path, kind):
    spec = OFFICE_FORMATS[kind]
    namespace = spec.mime.split(".")[-2]
    types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f'<Override PartName="/{spec.part}" ContentType="{spec.mime}.main+xml"/></Types>'
    )
    relations = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        f'Target="{spec.part}"/></Relationships>'
    )
    parts = {
        spec.part: f'<{spec.root} xmlns="http://schemas.openxmlformats.org/{namespace}/2006/main"/>',
        "[Content_Types].xml": types,
        "_rels/.rels": relations,
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    assert identify_bytes(tmp_path, output.getvalue())["format"] == kind
    macro = rewrite(output.getvalue(), **{"[Content_Types].xml": types.replace(".main+xml", ".macroEnabled.main+xml")})
    assert identify_bytes(tmp_path, macro)["status"] == "unsupported"
    external = relations.replace("</Relationships>",
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        'Target="https://example.invalid/image.png" TargetMode="External"/></Relationships>')
    assert identify_bytes(tmp_path, rewrite(output.getvalue(), **{"_rels/.rels": external}))["status"] == "unsupported"


def biff_book(tokens, extra=b""):
    def record(kind, payload=b""):
        return struct.pack("<HH", kind, len(payload)) + payload

    def bof(kind):
        return record(0x0809, struct.pack("<HH", 0x0600, kind) + bytes(12))

    globals_bof = bof(5)
    tab = struct.pack("<I", len(globals_bof) + 13 + 4) + b"\x00\x00\x01\x00A"
    formula = bytes(20) + struct.pack("<H", len(tokens)) + tokens
    return (globals_bof + record(0x85, tab) + record(0x0A) + bof(0x10)
            + record(0x06, formula) + extra + record(0x0A))


def test_biff8_inspects_declared_worksheet_formula_records():
    assert inspect_workbook(biff_book(b"\x44\x01\x00\x00\x00\x1e\x02\x00\x05")) == "identified"
    assert inspect_workbook(biff_book(b"\x41\x22\x00")) == "identified"
    # An ordinary string formula and a local name need separate qualification.
    assert inspect_workbook(biff_book(b"\x17\x01\x00X")) == "unsupported"
    assert inspect_workbook(biff_book(b"\x43\x01\x00\x00\x00")) == "unsupported"
    assert inspect_workbook(biff_book(b"\x1f\x01")) == "unsupported"
    assert inspect_workbook(biff_book(b"\x1e\x02\x00", struct.pack("<HH", 0x04BC, 0))) == "unsupported"
    assert inspect_workbook(biff_book(b"\x1e\x02\x00")[:-1]) == "malformed"
