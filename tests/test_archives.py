"""Archive limits, content routing, and output validation regressions."""
import gzip
import io
import tarfile
import zipfile

import pytest

from app.adapters import archives, archive_streams
from app.adapters.identification import identify
from app.archive_formats import ARCHIVES, TAR_BY_CODEC, validate_archive_options
from app.registry import DIRECT_EDGES, INPUT_IDS, canonical_output
from archive_fixtures import COMPRESS, archive_inputs, invalid_archives, tar_sample


def test_archive_registry_and_aliases():
    assert len(INPUT_IDS) == 54
    assert {edge.id for edge in DIRECT_EDGES if edge.source in ARCHIVES} == {
        f"{source}.to.{target}" for source, spec in ARCHIVES.items() for target, other in ARCHIVES.items()
        if source != target and spec.stream == other.stream
    }
    assert canonical_output(".TAR.GZ") == "tgz"
    assert canonical_output("tar.bz2") == "tbz2"
    assert canonical_output("tar.xz") == "txz"
    assert validate_archive_options("xz", {"compression_level": 6}) == {"compression_level": 6}
    for options in ({"compression_level": 7}, {"compression_level": True}, {"compression_method": "store"}):
        with pytest.raises(ValueError):
            validate_archive_options("xz", options)


@pytest.mark.parametrize("name", invalid_archives())
def test_rejected_archives_leave_no_result(tmp_path, name):
    source, data = invalid_archives()[name]
    original, result = tmp_path / "input", tmp_path / "output"
    original.write_bytes(data)
    target = next(kind for kind, spec in ARCHIVES.items() if kind != source and spec.stream == ARCHIVES[source].stream)
    with pytest.raises((ValueError, OSError, EOFError, tarfile.HeaderError, zipfile.BadZipFile)):
        archives.convert(original, result, source, target, options={})
    assert original.read_bytes() == data and set(tmp_path.iterdir()) == {original}


def test_expansion_limits_are_checked_before_and_during_copy(tmp_path, monkeypatch):
    source, result = tmp_path / "input", tmp_path / "output"
    raw = b"payload" * 2048
    monkeypatch.setattr(archives, "MAX_MEMBER", 8192)
    source.write_bytes(tar_sample([("data", tarfile.REGTYPE, raw)]))
    with pytest.raises(archive_streams.ArchiveLimit, match="Declared"):
        archives.convert(source, result, "tar", "zip", options={})
    assert not result.exists()
    monkeypatch.setattr(archives, "MAX_EXPANDED", 8192)
    source.write_bytes(gzip.compress(raw))
    assert identify(source)["format"] == "gz"
    with pytest.raises(archive_streams.ArchiveLimit, match="Expanded byte"):
        archives.convert(source, result, "gz", "xz", options={})
    assert not result.exists()


def test_empty_archives_and_compound_content(tmp_path):
    source, result = tmp_path / "misleading.gz", tmp_path / "output"
    source.write_bytes(tar_sample([]))
    assert identify(source)["format"] == "tar"
    archives.convert(source, result, "tar", "zip", options={})
    assert identify(result)["format"] == "zip" and archives.manifest(result, "zip") == (0, {})
    source.write_bytes(gzip.compress(source.read_bytes()))
    assert identify(source)["format"] == "tgz"
    assert identify(source, allow_archives=False)["status"] == "unavailable"


def test_zip_streaming_descriptor_and_reserved_office_markers(tmp_path):
    class NonSeeking(io.BytesIO):
        def seek(self, *args):
            raise OSError("Fixture stream cannot seek")

    source, result = tmp_path / "input", tmp_path / "output"
    raw = NonSeeking()
    with zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED) as writer:
        writer.writestr("data", b"bytes")
    source.write_bytes(raw.getvalue())
    archives.convert(source, result, "zip", "tar", options={})
    with tarfile.open(result) as archive:
        assert archive.extractfile("data").read() == b"bytes"
    with zipfile.ZipFile(source, "w") as writer:
        writer.writestr("META-INF/manifest.xml", b"")
    assert identify(source)["status"] == "unsupported"


@pytest.mark.parametrize("member", ["mimetype", "[Content_Types].xml"])
def test_zip_method_is_checked_before_opening_declarations(tmp_path, monkeypatch, member):
    source = tmp_path / "input"
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_BZIP2) as writer:
        writer.writestr(member, b"synthetic declaration")
        if member == "[Content_Types].xml":
            writer.writestr("word/document.xml", b"fixture", compress_type=zipfile.ZIP_STORED)
            writer.writestr("_rels/.rels", b"fixture", compress_type=zipfile.ZIP_STORED)

    def unexpected_open(*args, **kwargs):
        pytest.fail("Identification opened a member with an unsupported ZIP method")

    monkeypatch.setattr(zipfile.ZipFile, "open", unexpected_open)
    assert identify(source)["status"] == "unsupported"


@pytest.mark.parametrize("codec", COMPRESS)
def test_zero_prefix_identifies_only_complete_empty_tar(tmp_path, codec):
    path = tmp_path / "stream"
    for data in (bytes(1024) + b"content", bytes(32 * 1024)):
        path.write_bytes(COMPRESS[codec](data))
        assert identify(path)["format"] == codec
    path.write_bytes(COMPRESS[codec](tar_sample([])))
    assert identify(path)["format"] == TAR_BY_CODEC[codec]


def test_archive_inputs_are_identified_by_content(tmp_path):
    path = tmp_path / "file.docx"
    for kind, raw in archive_inputs().items():
        path.write_bytes(raw)
        assert identify(path)["format"] == kind
