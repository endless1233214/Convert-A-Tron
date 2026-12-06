from __future__ import annotations

import os
import shutil
from pathlib import Path

from pypdf import PdfReader

from .. import config
from ..office_formats import OFFICE_FORMATS
from .office_kit import export
from .office_policy import safe_hyperlink

PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>0</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>1</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Filter/Import/VBA">
    <prop oor:name="Load" oor:op="fuse"><value>false</value></prop>
    <prop oor:name="Save" oor:op="fuse"><value>false</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Filter/Import/VBA">
    <prop oor:name="Load" oor:op="fuse"><value>false</value></prop>
    <prop oor:name="Save" oor:op="fuse"><value>false</value></prop>
    <prop oor:name="UseExport" oor:op="fuse"><value>false</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Impress/Filter/Import/VBA">
    <prop oor:name="Load" oor:op="fuse"><value>false</value></prop>
    <prop oor:name="Save" oor:op="fuse"><value>false</value></prop>
  </item>
</oor:items>"""


def convert(source: Path, destination: Path, input_format: str, output_format: str) -> None:
    profile = destination.parent / "office-profile"
    user = profile / "user"
    user.mkdir(parents=True)
    (user / "registrymodifications.xcu").write_text(PROFILE, encoding="utf-8")
    staged = None
    try:
        if input_format == "xls" and output_format == "xlsx" and source.parent != destination.parent:
            # Calc's XLSX exporter can fail after loading an extensionless
            # retained workbook outside the writable attempt directory.
            staged = destination.parent / "source.xls"
            with source.open("rb") as original, os.fdopen(
                os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), "wb"
            ) as copy:
                shutil.copyfileobj(original, copy)
            source = staged
        export(source, destination, profile, OFFICE_FORMATS[input_format].family, output_format)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    if output_format == "pdf":
        with destination.open("rb") as handle:
            pdf = PdfReader(handle)
            if pdf.is_encrypted or not 1 <= len(pdf.pages) <= config.MAX_PDF_PAGES:
                raise ValueError("Invalid Office PDF export")
            root = pdf.root_object
            names = root.get("/Names")
            if ("/AA" in root or "/AcroForm" in root or "/AF" in root
                    or (names and {"/JavaScript", "/EmbeddedFiles"} & names.get_object().keys())):
                raise ValueError("Office PDF contains active content")
            action = root.get("/OpenAction")
            if action and isinstance(action.get_object(), dict):
                raise ValueError("Office PDF contains an opening action")
            for page in pdf.pages:
                if "/AA" in page or "/AF" in page:
                    raise ValueError("Office PDF contains an active page")
                for ref in page.get("/Annots", ()):
                    annotation = ref.get_object()
                    if "/AA" in annotation or annotation.get("/Subtype") in {"/FileAttachment", "/RichMedia", "/Screen", "/Widget"}:
                        raise ValueError("Office PDF contains an active annotation")
                    if action := annotation.get("/A"):
                        action = action.get_object()
                        if "/Next" in action or (action.get("/S") != "/GoTo" and not (
                            action.get("/S") == "/URI" and safe_hyperlink(str(action.get("/URI", "")))
                        )):
                            raise ValueError("Office PDF contains a prohibited action")
