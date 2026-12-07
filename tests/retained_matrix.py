"""Run all registered direct edges under actual retained-worker isolation."""
from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import tarfile
import uuid
import subprocess
import wave
import zipfile
from pathlib import Path

from PIL import Image
from pillow_heif import from_pillow
from pypdf import PdfReader, PdfWriter

from app.archive_formats import ARCHIVES
from app.archive_fixtures import archive_inputs, check_archive_output, invalid_archives, tar_sample
from app.image_formats import ADVANCED_IMAGES
from app.image_fixtures import advanced_sample, check_image_output, check_sequence_output, sequence_sample
from app.image_options import SEQUENCE_FIDELITY
from app.formats import IMAGE_OUTPUTS
from app.registry import BY_PAIR, DIRECT_EDGES, PDF_RENDER, name_hint, options_for
from app.media_formats import MEDIA
from app.media_fixtures import check_media_output, check_media_settings, media_inputs
from app.office_formats import OFFICE_FORMATS
from app.office_fixtures import SEED, check_office_content, check_office_pdf, office_seed
from app.supervision import Attempt, Outcome

WAV = 'sample.wav'


def run_tool(*args):
    proc = subprocess.run(args, capture_output=True, timeout=20)
    if proc.returncode:
        raise RuntimeError(f'{args[0]} fixture generation failed: {proc.stderr.decode(errors="replace")}')
    return proc.stdout


def office_convert(folder: Path, name: str, source: str, destination: str) -> bytes:
    (folder / f"{name}.{destination}").unlink(missing_ok=True)
    run_tool("env", f"HOME={folder}", "libreoffice", f"-env:UserInstallation={(folder / 'profile').as_uri()}",
             "--headless", "--convert-to", f"{destination}:{OFFICE_FORMATS[destination].filter}",
             "--outdir", str(folder), str(folder / f"{name}.{source}"))
    return (folder / f"{name}.{destination}").read_bytes()


def fixtures(folder: Path) -> dict:
    image = Image.new('RGB', (64, 48), (24, 160, 72))
    for kind in IMAGE_OUTPUTS:
        if kind in ADVANCED_IMAGES or kind == 'heic':
            continue
        image.save(folder / f'sample.{kind}', format={'jpg': 'JPEG', 'tiff': 'TIFF'}.get(kind, kind.upper()))
    from_pillow(image).save(folder / 'sample.heic')
    for kind in ADVANCED_IMAGES:
        (folder / f'sample.{kind}').write_bytes(advanced_sample(kind))
    with wave.open(str(folder / WAV), 'wb') as out:
        out.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        out.writeframes(bytes(16000))
    media_inputs(run_tool, folder)
    run_tool('ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=64x48:r=10:d=0.5',
             '-c:v','libx264','-threads','1',str(folder / 'silent.mp4'))
    for kind in SEED.values():
        (folder / f"sample.{kind}").write_bytes(office_seed(kind))
    for kind, spec in OFFICE_FORMATS.items():
        if kind not in SEED.values():
            office_convert(folder, "sample", SEED[spec.family], kind)
    pdf = PdfWriter()
    pdf.add_blank_page(width=144, height=144)
    with (folder / 'sample.pdf').open('wb') as out:
        pdf.write(out)
    for kind, data in archive_inputs().items():
        (folder / f'sample.{kind}').write_bytes(data)
    return {p.suffix[1:]: p for p in folder.glob('sample.*')}


def execute(lifetime, parent, source, args, expected=Outcome.SUCCESS):
    with_source = hashlib.sha256(source.read_bytes()).hexdigest()
    before = source.stat()
    attempt = Attempt.create(parent / uuid.uuid4().hex, source).start(lifetime, 'app.retained_worker:run', 20, arguments=args).wait()
    assert attempt.outcome is expected, (args, attempt.outcome, expected)
    if expected is not Outcome.SUCCESS:
        assert not (attempt.attempt.path / 'identification.json').exists()
        data = None
    elif args[0] == 'identify':
        data = json.loads((attempt.attempt.path / 'identification.json').read_bytes())
    else:
        kind = args[2]
        with attempt.verified_result(kind) as (fd, size, digest):
            raw = os.read(fd, size)
            assert len(raw) == size and hashlib.sha256(raw).hexdigest() == digest
            if kind == 'pdf':
                assert len(PdfReader(io.BytesIO(raw)).pages) >= 1
            elif args[0] == 'pdf-to-images':
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    assert archive.namelist() == ['page-1.png']
            elif kind in IMAGE_OUTPUTS:
                options = json.loads(args[3]) if len(args) > 3 else {}
                if options.get('preserve_sequence'):
                    check_sequence_output(raw, args[1], kind, source.read_bytes())
                elif 'frame' not in options:
                    check_image_output(raw, args[1], kind)
        data = raw
    assert hashlib.sha256(source.read_bytes()).hexdigest() == with_source and source.stat().st_ctime_ns == before.st_ctime_ns
    shutil.rmtree(attempt.attempt.path)
    return data


def exercise_archive_limits(base, lifetime, isolated):
    for name, (source, data) in invalid_archives().items():
        path = isolated / name
        path.write_bytes(data)
        path.chmod(0o400)
        target = next(kind for kind, spec in ARCHIVES.items() if
                      kind != source and spec.stream == ARCHIVES[source].stream)
        execute(lifetime, base, path, ("convert", source, target), Outcome.FAILURE)

    import bz2
    from app.adapters.archive_streams import MAX_MEMBER

    declared = tarfile.TarInfo("large.bin")
    declared.size = MAX_MEMBER + 1
    path = isolated / "declared-size"
    path.write_bytes(declared.tobuf(format=tarfile.USTAR_FORMAT) + bytes(1024))
    path.chmod(0o400)
    execute(lifetime, base, path, ("convert", "tar", "zip"), Outcome.FAILURE)

    path = isolated / "actual-expanded-size"
    path.write_bytes(bz2.compress(b"synthetic expansion fixture\n" * 480_000))
    path.chmod(0o400)
    execute(lifetime, base, path, ("convert", "bz2", "xz"), Outcome.FAILURE)

    import gzip

    path = isolated / "archive-workload"
    sample = random.Random(9822).randbytes(16 * 1024 * 1024)
    path.write_bytes(tar_sample([("data.bin", tarfile.REGTYPE, sample)]))
    path.chmod(0o400)
    args = ("convert", "tar", "tgz", '{"compression_level":1}')
    raw = execute(lifetime, base, path, args)
    with tarfile.open(fileobj=io.BytesIO(gzip.decompress(raw)), mode="r:") as archive:
        assert archive.extractfile("data.bin").read() == sample
    for expected in (Outcome.CANCELLED, Outcome.TIMEOUT):
        running = Attempt.create(base / uuid.uuid4().hex, path).start(
            lifetime, "app.retained_worker:run", 0.001 if expected is Outcome.TIMEOUT else 20, arguments=args)
        if expected is Outcome.CANCELLED:
            running.cancel()
        finished = running.wait()
        assert finished.outcome is expected and running.launcher.returncode == expected
        shutil.rmtree(finished.attempt.path)
    execute(lifetime, Path("/bounded"), path, args, Outcome.STORAGE)
    assert {p.name for p in isolated.iterdir()} >= {"archive-workload", "declared-size", "actual-expanded-size"}
    assert not (base / "report.txt").exists()
    print("PASS archive limits, 16 MiB workload, cancellation, timeout, positive reaping and storage exhaustion", flush=True)


def exercise_matrix(base: Path, lifetime):
    source_dir = base / 'fixtures'
    source_dir.mkdir(mode=0o700)
    samples = fixtures(source_dir)
    isolated = base / 'inputs'
    isolated.mkdir(mode=0o700)
    canonical = {}
    kinds = {edge.source for edge in (*DIRECT_EDGES, PDF_RENDER)}
    for kind in sorted(kinds):
        fixture = samples[kind]
        # Exercise true canonical names with no trusted extension.
        path = isolated / str(len(canonical))
        path.write_bytes(fixture.read_bytes())
        path.chmod(0o400)
        canonical[kind] = path
        data = execute(lifetime, base, path, ('identify','upload','json'))
        assert data['format'] == kind and data['status'] == 'identified', data

    execute(lifetime, base, canonical["odt"], ("convert", "odt", "ods"), Outcome.FAILURE)
    execute(lifetime, base, canonical["odt"], ("convert", "odt", "docx", '{"quality":90}'), Outcome.FAILURE)
    protected = isolated / "encrypted-office"
    with zipfile.ZipFile(io.BytesIO(office_seed("ods"))) as original, zipfile.ZipFile(protected, "w") as encrypted:
        for name in original.namelist():
            item = original.read(name)
            if name == "META-INF/manifest.xml":
                item = item.replace(
                    b'manifest:media-type="text/xml"/>',
                    b'manifest:media-type="text/xml"><manifest:encryption-data/></manifest:file-entry>',
                )
            encrypted.writestr(name, item)
    protected.chmod(0o400)
    assert execute(lifetime, base, protected, ("identify", "upload", "json"))["status"] == "encrypted"
    execute(lifetime, base, protected, ("convert", "ods", "xlsx"), Outcome.FAILURE)
    settings = ("convert", "odt", "docx")
    running = Attempt.create(base / uuid.uuid4().hex, canonical["odt"]).start(
        lifetime, "app.retained_worker:run", 20, arguments=settings)
    running.cancel()
    finished = running.wait()
    assert finished.outcome is Outcome.CANCELLED and running.launcher.returncode == Outcome.CANCELLED
    shutil.rmtree(finished.attempt.path)
    bounded = Path("/bounded")
    exhausted = Attempt.create(bounded / uuid.uuid4().hex, canonical["odt"])
    with (bounded / "office-pressure").open("w+b") as filler:
        free = os.statvfs(bounded)
        os.posix_fallocate(filler.fileno(), 0, free.f_bavail * free.f_frsize)
        finished = exhausted.start(lifetime, "app.retained_worker:run", 20, arguments=settings).wait()
        assert finished.outcome is Outcome.STORAGE
        assert not (finished.attempt.path / "output.docx").exists()
    (bounded / "office-pressure").unlink()
    shutil.rmtree(exhausted.path)
    print("PASS retained Office rejection, encryption, cancellation with reaping and storage exhaustion", flush=True)

    for edge in (*DIRECT_EDGES, PDF_RENDER):
        raw = execute(lifetime, base, canonical[edge.source], (edge.operation, edge.source, edge.destination))
        if edge.source in OFFICE_FORMATS and edge.destination == "pdf":
            check_office_pdf(raw, OFFICE_FORMATS[edge.source].family)
        if edge.destination in OFFICE_FORMATS:
            spec = OFFICE_FORMATS[edge.destination]
            target = SEED[spec.family]
            if edge.destination != target:
                (source_dir / f"readback.{edge.destination}").write_bytes(raw)
                raw = office_convert(source_dir, "readback", edge.destination, target)
            check_office_content(raw, edge.source, edge.destination)
        if edge.operation == 'convert' and edge.destination in ARCHIVES:
            check_archive_output(raw, edge.destination)
        if edge.destination in MEDIA:
            checked = source_dir / f"checked.{edge.destination}"
            checked.write_bytes(raw)
            check_media_output(run_tool, checked, edge.destination)

    exercise_archive_limits(base, lifetime, isolated)

    def media_convert(name, target, options):
        source = isolated / name
        source.write_bytes((source_dir / name).read_bytes())
        source.chmod(0o400)
        try:
            return execute(lifetime, base, source, ("convert", source.suffix[1:], target, json.dumps(options)))
        finally:
            source.unlink()

    check_media_settings(run_tool, lambda name, raw: (source_dir / name).write_bytes(raw), media_convert, source_dir)
    video = source_dir / "variable.mp4"
    args = ("convert", "mp4", "mkv", '{"video_codec":"av1","resolution":"1080p"}')
    running = Attempt.create(base / uuid.uuid4().hex, video).start(
        lifetime, "app.retained_worker:run", 20, arguments=args)
    running.cancel()
    finished = running.wait()
    assert finished.outcome is Outcome.CANCELLED
    shutil.rmtree(finished.attempt.path)
    attempt = Attempt.create(base / uuid.uuid4().hex, video)
    finished = attempt.start(lifetime, "app.retained_worker:run", 0.01, arguments=args).wait()
    assert finished.outcome is Outcome.TIMEOUT
    shutil.rmtree(finished.attempt.path)
    execute(lifetime, Path("/bounded"), video, ("convert", "mp4", "mkv"), Outcome.STORAGE)
    print("PASS media track options, decoded precision, cancellation, timeout and storage exhaustion", flush=True)

    for source, output in SEQUENCE_FIDELITY:
        path = isolated / f"sequence-{source}"
        path.write_bytes(sequence_sample(source))
        path.chmod(0o400)
        options = {"preserve_sequence": True}
        if output == "webp":
            options["lossless"] = True
        execute(lifetime, base, path, ("convert", source, output, json.dumps(options)))
    sequence = isolated / 'sequence'
    frames = [Image.new('RGB', (64, 48), (0, 0, 210)), Image.new('RGB', (64, 48), (180, 0, 0))]
    frames[0].save(sequence, 'TIFF', save_all=True, append_images=frames[1:])
    sequence.chmod(0o400)
    assert execute(lifetime, base, sequence, ('identify', 'upload', 'json'))['characteristics']['frames'] == 2
    raw = execute(lifetime, base, sequence, ('convert', 'tiff', 'png', '{"frame":1}'))
    with Image.open(io.BytesIO(raw)) as image:
        assert image.getpixel((30, 30)) == (180, 0, 0)
    excessive = isolated / 'excessive'
    frames[0].save(excessive, 'TIFF', save_all=True, append_images=[frames[1]] * 64)
    excessive.chmod(0o400)
    assert execute(lifetime, base, excessive, ('identify', 'upload', 'json'))['status'] != 'identified'
    modes = '{"preserve_sequence":true,"frame":1}'
    execute(lifetime, base, sequence, ('convert', 'tiff', 'tiff', modes), Outcome.FAILURE)
    execute(lifetime, base, excessive, ('convert', 'tiff', 'tiff', '{"preserve_sequence":true}'), Outcome.FAILURE)
    storage_source = isolated / 'storage-sequence'
    large = Image.new('RGB', (256, 256), 'green')
    large.save(storage_source, 'TIFF', save_all=True, append_images=[Image.new('RGB', large.size, 'blue')])
    storage_source.chmod(0o400)
    settings = ('convert', 'tiff', 'tiff', '{"preserve_sequence":true}')
    execute(lifetime, Path('/bounded'), storage_source, settings, Outcome.STORAGE)
    running = Attempt.create(base / uuid.uuid4().hex, storage_source).start(
        lifetime, 'app.retained_worker:run', 20, arguments=settings)
    running.cancel()
    finished = running.wait()
    assert finished.outcome is Outcome.CANCELLED
    shutil.rmtree(finished.attempt.path)
    silent = isolated / 'silent'
    silent.write_bytes((source_dir / 'silent.mp4').read_bytes())
    silent.chmod(0o400)
    data = execute(lifetime, base, silent, ('identify','upload','json'))
    options = options_for(data['format'], data['characteristics'])
    assert options and BY_PAIR['mp4','mp3'] not in options
    aliases = {'jpeg':'jpg', 'tif':'tiff', 'hif':'heic'}
    for alias, kind in aliases.items():
        alias_input = isolated / f'alias.{alias.upper()}'
        alias_input.write_bytes(canonical[kind].read_bytes())
        alias_input.chmod(0o400)
        data = execute(lifetime, base, alias_input, ('identify','upload','json'))
        assert data['format'] == name_hint(alias) == kind
    print(f'PASS retained matrix {len(DIRECT_EDGES)} direct pairs, PDF rendering, content identification and track exclusion', flush=True)
    print('Retained direct edges ' + json.dumps(sorted(edge.id for edge in DIRECT_EDGES)), flush=True)
    print('Retained sequence edges ' + json.dumps(sorted(BY_PAIR[pair].id for pair in SEQUENCE_FIDELITY)), flush=True)
