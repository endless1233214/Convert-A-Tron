"""Synthetic three-family Office fixtures and semantic readback checks."""
from __future__ import annotations

import io
import math
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
from pypdf import PdfReader

from app.office_formats import OFFICE_FORMATS

TEXT = "Convert A Tron qualification"
UNICODE = "Café Ω"
SHEETS = ("Ledger", "Summary")
TITLES = ("First slide", "Second slide")
NS = {
    **{name: f"urn:oasis:names:tc:opendocument:xmlns:{name}:1.0"
       for name in ("office", "text", "table", "style", "manifest")},
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "number": "urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "of": "urn:oasis:names:tc:opendocument:xmlns:of:1.2",
}
SEED = {spec.family: kind for kind, spec in OFFICE_FORMATS.items() if spec.container == "odf"}

PICTURE = ('<draw:frame draw:name="Sample picture" text:anchor-type="as-char" '
           'svg:x="2cm" svg:y="4cm" svg:width="2cm" svg:height="1cm">'
           '<draw:image xlink:href="Pictures/sample.png" xlink:type="simple" '
           'xlink:show="embed" xlink:actuate="onLoad"/></draw:frame>')
DOCUMENT = (
    f'<text:h text:outline-level="1" text:style-name="Heading_20_1">{TEXT}</text:h>'
    f'<text:p>{UNICODE} in the first paragraph.</text:p><text:p>A second paragraph.</text:p>'
    '<table:table table:name="Notes"><table:table-column/><table:table-row>'
    '<table:table-cell office:value-type="string"><text:p>Editable table cell</text:p></table:table-cell>'
    f'</table:table-row></table:table><text:p>{PICTURE}</text:p>'
)
SPREADSHEET = (
    f'<table:table table:name="{SHEETS[0]}"><table:table-column table:number-columns-repeated="3"/>'
    '<table:table-row><table:table-cell office:value-type="string" table:number-columns-spanned="2" '
    f'table:style-name="Bold"><text:p>{TEXT} {UNICODE}</text:p></table:table-cell><table:covered-table-cell/>'
    '<table:table-cell office:value-type="boolean" office:boolean-value="true"><text:p>TRUE</text:p>'
    '</table:table-cell></table:table-row><table:table-row>'
    '<table:table-cell office:value-type="float" office:value="21"><text:p>21</text:p></table:table-cell>'
    '<table:table-cell table:formula="of:=[.A2]*2" office:value-type="float" office:value="42">'
    '<text:p>42</text:p></table:table-cell>'
    '<table:table-cell table:style-name="Date" office:value-type="date" office:date-value="2024-02-29">'
    '<text:p>2024-02-29</text:p></table:table-cell></table:table-row></table:table>'
    f'<table:table table:name="{SHEETS[1]}"><table:table-column/><table:table-row>'
    '<table:table-cell office:value-type="string"><text:p>Second worksheet</text:p>'
    '</table:table-cell></table:table-row></table:table>'
)
PRESENTATION = "".join(
    f'<draw:page draw:name="{title}">'
    f'<draw:frame draw:name="Editable box" svg:x="{index + 1}cm" svg:y="1cm" svg:width="12cm" svg:height="2cm">'
    f'<draw:text-box><text:p>{title} · {TEXT} {UNICODE}</text:p></draw:text-box></draw:frame>'
    f'{PICTURE}</draw:page>' for index, title in enumerate(TITLES)
)
STYLES = {
    "text": ('<style:style style:name="Heading_20_1" style:display-name="Heading 1" '
             'style:family="paragraph" style:default-outline-level="1"/>'),
    "spreadsheet": (
        '<number:date-style style:name="ISODate"><number:year number:style="long"/><number:text>-</number:text>'
        '<number:month number:style="long"/><number:text>-</number:text>'
        '<number:day number:style="long"/></number:date-style>'
        '<style:style style:name="Date" style:family="table-cell" style:data-style-name="ISODate"/>'
        '<style:style style:name="Bold" style:family="table-cell"><style:text-properties fo:font-weight="bold"/>'
        '</style:style>'
    ),
    "presentation": "",
}


def office_seed(kind: str, *, extra: str = "", extra_parts: dict | None = None) -> bytes:
    spec = OFFICE_FORMATS[kind]
    body = {"text": DOCUMENT, "spreadsheet": SPREADSHEET, "presentation": PRESENTATION}[spec.family]
    namespaces = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NS.items())
    content = (f'<office:document-content {namespaces} office:version="1.3">'
               f'<office:automatic-styles>{STYLES[spec.family]}</office:automatic-styles>'
               f'<office:body><office:{spec.family}>{body}{extra}</office:{spec.family}></office:body>'
               '</office:document-content>')
    manifest = (f'<manifest:manifest xmlns:manifest="{NS["manifest"]}" manifest:version="1.3">'
                f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{spec.mime}"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '<manifest:file-entry manifest:full-path="Pictures/sample.png" manifest:media-type="image/png"/>'
                '</manifest:manifest>')
    picture = io.BytesIO()
    Image.new("RGB", (40, 20), (32, 144, 224)).save(picture, "PNG")
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", spec.mime, compress_type=zipfile.ZIP_STORED)
        archive.writestr("content.xml", content)
        archive.writestr("META-INF/manifest.xml", manifest)
        archive.writestr("Pictures/sample.png", picture.getvalue())
        for name, data in (extra_parts or {}).items():
            archive.writestr(name, data)
    return result.getvalue()


def attribute(node: ET.Element, name: str) -> str | None:
    prefix, local = name.split(":")
    return node.get(f"{{{NS[prefix]}}}{local}")


def text(node: ET.Element) -> str:
    return "".join(node.itertext())


def check_picture(archive: zipfile.ZipFile, image: ET.Element) -> None:
    part = attribute(image, "xlink:href").removeprefix("./")
    with Image.open(io.BytesIO(archive.read(part))) as picture:
        picture.load()
        assert picture.width >= 20 and picture.height >= 10


def check_office_content(data: bytes, family: str) -> None:
    """Inspect the original ODF output or an independent ODF readback."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ET.fromstring(archive.read("content.xml"))
        body = root.find(f"office:body/office:{family}", NS)
        assert body is not None
        if family == "text":
            headings = body.findall("text:h", NS)
            assert any(TEXT in text(h) and attribute(h, "text:outline-level") == "1" for h in headings)
            paragraphs = [text(p) for p in body.findall("text:p", NS)]
            assert f"{UNICODE} in the first paragraph." in paragraphs
            assert "A second paragraph." in paragraphs
            assert "Editable table cell" in text(body.find(".//table:table-cell", NS))
            check_picture(archive, body.find(".//draw:image", NS))
        elif family == "spreadsheet":
            sheets = body.findall("table:table", NS)
            assert [attribute(sheet, "table:name") for sheet in sheets] == list(SHEETS)
            cells = sheets[0].findall(".//table:table-cell", NS)
            assert f"{TEXT} {UNICODE}" in text(cells[0])
            assert attribute(cells[0], "table:number-columns-spanned") == "2"
            assert attribute(cells[1], "office:boolean-value") == "true"
            assert attribute(cells[2], "office:value") == "21"
            assert attribute(cells[3], "office:value") == "42"
            assert attribute(cells[3], "table:formula") == "of:=[.A2]*2"
            assert (attribute(cells[4], "office:value-type"), attribute(cells[4], "office:date-value")) == (
                "date", "2024-02-29",
            )
            style_name = attribute(cells[0], "table:style-name")
            styles = [root, ET.fromstring(archive.read("styles.xml"))] if "styles.xml" in archive.namelist() else [root]
            assert any(attribute(style, "style:name") == style_name
                       and (prop := style.find("style:text-properties", NS)) is not None
                       and attribute(prop, "fo:font-weight") == "bold"
                       for part in styles for style in part.findall(".//style:style", NS))
            assert "Second worksheet" in text(sheets[1])
        else:
            slides = body.findall("draw:page", NS)
            assert len(slides) == len(TITLES)
            for index, (slide, title) in enumerate(zip(slides, TITLES)):
                frame = next(shape for shape in slide if title in text(shape)
                             and shape.find(".//text:p", NS) is not None)
                assert f"{title} · {TEXT} {UNICODE}" in text(frame)
                for key, target in (("x", index + 1), ("y", 1), ("width", 12), ("height", 2)):
                    value = attribute(frame, f"svg:{key}")
                    assert value.endswith("cm") and math.isclose(float(value[:-2]), target, abs_tol=0.20), (key, value)
                check_picture(archive, slide.find(".//draw:image", NS))


def check_office_pdf(data: bytes, family: str) -> None:
    with io.BytesIO(data) as stream:
        pages = [" ".join(page.extract_text().split()) for page in PdfReader(stream).pages]
    combined = " ".join(pages)
    if family == "text":
        assert TEXT in combined and UNICODE in combined and "Editable table cell" in combined
    elif family == "spreadsheet":
        assert all(name in combined for name in SHEETS)
        assert "Second worksheet" in combined and "21 42 2024-02-29" in combined
    else:
        assert len(pages) == len(TITLES)
        for page, title in zip(pages, TITLES):
            assert title in page and TEXT in page and UNICODE in page
