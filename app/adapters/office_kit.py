"""Invoke the existing LibreOffice library without its shared socket launcher."""
from __future__ import annotations

import ctypes as C
import errno
from pathlib import Path

PROGRAM = Path("/usr/lib/libreoffice/program")
LIBRARY = PROGRAM / "libmergedlo.so"
PTR = C.c_void_p
STR = C.c_char_p
DESTROY = C.CFUNCTYPE(None, PTR)
DOCUMENT_TYPES = {"text": 0, "spreadsheet": 1, "presentation": 2}


class KitClass(C.Structure):
    _fields_ = [
        ("size", C.c_size_t), ("destroy", DESTROY), ("load", C.CFUNCTYPE(PTR, PTR, STR)),
        ("error", C.CFUNCTYPE(PTR, PTR)), ("load_options", C.CFUNCTYPE(PTR, PTR, STR, STR)),
        ("free_error", DESTROY),
    ]


class DocClass(C.Structure):

    _fields_ = [
        ("size", C.c_size_t), ("destroy", DESTROY), ("save", C.CFUNCTYPE(C.c_int, PTR, STR, STR, STR)),
        ("document_type", C.CFUNCTYPE(C.c_int, PTR)),
    ]


def vtable(handle: int, interface):
    address = C.cast(handle, C.POINTER(PTR))[0]
    if not address or C.cast(address, C.POINTER(C.c_size_t))[0] < C.sizeof(interface):
        raise RuntimeError("Unsupported LibreOfficeKit interface")
    return C.cast(address, C.POINTER(interface)).contents


def failure(kit: KitClass, office: int) -> None:
    detail = kit.error(office)
    if detail:
        try:
            message = (C.cast(detail, STR).value or b"")[:2048].lower()
        finally:
            kit.free_error(detail)
        if b"no space left" in message or b"disk quota exceeded" in message:
            raise OSError(errno.ENOSPC if b"no space left" in message else errno.EDQUOT, "Office workspace is full")
    raise ValueError("LibreOfficeKit could not convert the file")


def export(source: Path, destination: Path, profile: Path, family: str, output: str) -> None:
    # Stable prefix of the distro's LibreOfficeKit C ABI. Not a second engine.
    library = C.CDLL(str(LIBRARY), mode=C.RTLD_GLOBAL)
    hook = library.libreofficekit_hook_2
    hook.argtypes = [STR, STR]
    hook.restype = PTR
    office = hook(str(PROGRAM).encode(), profile.as_uri().encode())
    if not office:
        raise ValueError("LibreOfficeKit initialization failed")
    kit = vtable(office, KitClass)
    doc = kit.load_options(office, source.as_uri().encode(), b"EnableMacrosExecution=false,Batch=true")
    if not doc:
        failure(kit, office)
    methods = vtable(doc, DocClass)
    if methods.document_type(doc) != DOCUMENT_TYPES[family]:
        raise ValueError("LibreOfficeKit loaded a different document family")
    # Kit resolves this explicit extension through the loaded family's fixed
    # export map. Its load ABI uses content detection for the canonical path.
    if not methods.save(doc, destination.as_uri().encode(), output.encode("ascii"), None):
        failure(kit, office)
    # This API is called only from a single-job worker. Keep the engine alive
    # through output validation and let the OS release the native handles at exit.
