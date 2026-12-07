"""Office route metadata shared by identification, routing and qualification."""
from dataclasses import dataclass


@dataclass(frozen=True)
class OfficeFormat:
    family: str
    mime: str
    filter: str
    container: str
    part: str = ""
    root: str = ""
    description: str = ""


ODF_MIME = "application/vnd.oasis.opendocument."
OOXML_MIME = "application/vnd.openxmlformats-officedocument."
OFFICE_FORMATS = {
    "doc": OfficeFormat("text", "application/msword", "MS Word 97", "ole",
                        description="legacy Microsoft Word document"),
    "docx": OfficeFormat("text", OOXML_MIME + "wordprocessingml.document", "Office Open XML Text",
                         "ooxml", "word/document.xml", "document", "Microsoft Word document"),
    "odt": OfficeFormat("text", ODF_MIME + "text", "writer8", "odf",
                        description="OpenDocument text file"),
    "rtf": OfficeFormat("text", "application/rtf", "Rich Text Format", "rtf",
                        description="Rich Text Format document"),
    "xls": OfficeFormat("spreadsheet", "application/vnd.ms-excel", "MS Excel 97", "ole",
                        description="legacy Excel spreadsheet"),
    "xlsx": OfficeFormat("spreadsheet", OOXML_MIME + "spreadsheetml.sheet", "Calc Office Open XML",
                         "ooxml", "xl/workbook.xml", "workbook", "Excel spreadsheet"),
    "ods": OfficeFormat("spreadsheet", ODF_MIME + "spreadsheet", "calc8", "odf",
                        description="OpenDocument spreadsheet"),
    "ppt": OfficeFormat("presentation", "application/vnd.ms-powerpoint", "MS PowerPoint 97", "ole",
                        description="legacy PowerPoint presentation"),
    "pptx": OfficeFormat("presentation", OOXML_MIME + "presentationml.presentation",
                         "Impress MS PowerPoint 2007 XML", "ooxml", "ppt/presentation.xml",
                         "presentation", "PowerPoint presentation"),
    "odp": OfficeFormat("presentation", ODF_MIME + "presentation", "impress8", "odf",
                        description="OpenDocument presentation"),
}

PDF_FILTERS = {
    "text": "writer_pdf_Export",
    "spreadsheet": "calc_pdf_Export",
    "presentation": "impress_pdf_Export",
}

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06")
RTF_MAGIC = b"{\\rtf1"


def office_signature(head: bytes, kind: str) -> bool:
    container = OFFICE_FORMATS[kind].container
    if container == "rtf":
        return head.startswith(RTF_MAGIC) and head[len(RTF_MAGIC):len(RTF_MAGIC) + 1] in (
            b"\\", b" ", b"\r", b"\n", b"\t", b"{", b"}",
        )
    if container == "ole":
        return head.startswith(OLE_MAGIC)
    return head.startswith(ZIP_MAGIC)
