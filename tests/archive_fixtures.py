"""Synthetic archive samples and independent output checks for both worker paths."""
import bz2
import gzip
import io
import lzma
import random
import struct
import tarfile
import zipfile

from app.archive_formats import ARCHIVES

COMPRESS = {"gz": gzip.compress, "bz2": bz2.compress, "xz": lzma.compress}
DECOMPRESS = {"gz": gzip.decompress, "bz2": bz2.decompress, "xz": lzma.decompress}
FILES = {
    "δέντρο/子/file.bin": random.Random(8124).randbytes(96 * 1024),
    "δέντρο/repeated.txt": b"archive fixture\n" * 8192,
    "empty.bin": b"",
    "nested.zip": b"PK\x05\x06" + bytes(18),
}
DIRECTORIES = {"δέντρο", "δέντρο/子", "empty"}
STREAM = bytes(16 * 1024) + FILES["δέντρο/子/file.bin"] + FILES["δέντρο/repeated.txt"]


def tar_sample(entries):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, kind, contents in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            info.mode = 0o771
            info.mtime = 1650000000
            info.size = len(contents)
            archive.addfile(info, io.BytesIO(contents))
    return data.getvalue()


def archive_inputs():
    tar = tar_sample([(name, tarfile.DIRTYPE, b"") for name in sorted(DIRECTORIES)] +
                     [(name, tarfile.REGTYPE, data) for name, data in FILES.items()])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(DIRECTORIES):
            archive.mkdir(name)
        for name, data in FILES.items():
            archive.writestr(name, data)
    return {kind: (output.getvalue() if kind == "zip" else
                   COMPRESS[spec.codec](STREAM if spec.stream else tar) if spec.codec else tar)
            for kind, spec in ARCHIVES.items()}


def check_archive_output(raw, kind, *, method=None):
    spec = ARCHIVES[kind]
    if spec.codec:
        raw = DECOMPRESS[spec.codec](raw)
    if spec.stream:
        assert raw == STREAM
        return
    files, directories = {}, set()
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            assert archive.testzip() is None
            for info in archive.infolist():
                assert info.date_time == (1980, 1, 1, 0, 0, 0)
                if info.is_dir():
                    directories.add(info.filename.removesuffix("/"))
                    assert (info.external_attr >> 16) == 0o40755
                else:
                    files[info.filename] = archive.read(info)
                    assert (info.external_attr >> 16) == 0o100644
                    if method is not None:
                        assert info.compress_type == method
            assert len(archive.infolist()) == len(files) + len(directories)
    else:
        assert raw.endswith(bytes(1024)) and len(raw) % 512 == 0
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for info in archive:
                assert info.mtime == 0 and info.uid == info.gid == 0
                if info.isdir():
                    assert info.mode == 0o755
                    directories.add(info.name)
                else:
                    assert info.isfile() and info.mode == 0o644
                    files[info.name] = archive.extractfile(info).read()
            assert len(archive.getmembers()) == len(files) + len(directories)
    assert directories == DIRECTORIES and files == FILES


def invalid_archives():
    def try_zip(name):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr(name, b"synthetic")
        return stream.getvalue()

    zip_data = try_zip("report.txt")
    encrypted = bytearray(zip_data)
    central = zip_data.index(b"PK\x01\x02")
    struct.pack_into("<H", encrypted, 6, 1)
    struct.pack_into("<H", encrypted, central + 8, 1)
    valid_tar = tar_sample([("report.txt", tarfile.REGTYPE, b"test")])
    duplicate = [("dir/report.txt", tarfile.REGTYPE, b"")] * 2
    return {
        "zip-path": ("zip", try_zip("folder/../report.txt")),
        "zip-truncated": ("zip", zip_data[:-1]),
        "zip-encryption-flag": ("zip", bytes(encrypted)),
        "tar-path": ("tar", tar_sample([("C:/test.txt", tarfile.REGTYPE, b"")])),
        "tar-duplicate": ("tar", tar_sample(duplicate)),
        "tar-link": ("tar", tar_sample([("unsafe-link", tarfile.SYMTYPE, b"")])),
        "tar-fifo": ("tar", tar_sample([("unsafe-fifo", tarfile.FIFOTYPE, b"")])),
        "tar-header": ("tar", b"x" + valid_tar[1:]),
        "tar-truncated": ("tar", valid_tar[:512]),
        "tar-trailing": ("tar", valid_tar[:2048] + b"extra"),
        "gz-integrity": ("gz", gzip.compress(b"synthetic stream")[:-1]),
        "bz2-trailing": ("bz2", bz2.compress(b"synthetic stream") + b"tail"),
        "xz-concatenated": ("xz", lzma.compress(b"first") + lzma.compress(b"second")),
    }
