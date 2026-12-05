"""Run all registered direct edges under actual retained-worker isolation."""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import uuid
import subprocess
import wave
import zipfile
from pathlib import Path

from PIL import Image
from pillow_heif import from_pillow
from pypdf import PdfReader, PdfWriter

from app.image_formats import ADVANCED_IMAGES
from app.image_fixtures import advanced_sample, check_image_output, check_sequence_output, sequence_sample
from app.image_options import SEQUENCE_FIDELITY
from app.formats import IMAGE_OUTPUTS
from app.registry import BY_PAIR, DIRECT_EDGES, PDF_RENDER, name_hint, options_for
from app.retained_adapters import odt
from app.supervision import Attempt, Outcome

WAV = 'sample.wav'
TEXT = 'Retained input fixture'


def run_tool(*args):
    proc = subprocess.run(args, capture_output=True, timeout=20)
    if proc.returncode:
        raise RuntimeError(f'{args[0]} fixture generation failed: {proc.stderr.decode(errors="replace")}')


def office_seed(kind: str) -> bytes:
    if kind == 'odt':
        return odt()
    kind_name = 'spreadsheet' if kind == 'ods' else 'presentation'
    pkg = f'application/vnd.oasis.opendocument.{kind_name}'
    body = ('<office:spreadsheet><table:table table:name="Sheet"><table:table-row><table:table-cell office:value-type="string">'
            f'<text:p>{TEXT}</text:p></table:table-cell></table:table-row></table:table></office:spreadsheet>' if kind == 'ods'
            else '<office:presentation><draw:page draw:name="Slide"><draw:frame svg:width="4cm" svg:height="2cm">'
                 f'<draw:text-box><text:p>{TEXT}</text:p></draw:text-box></draw:frame></draw:page></office:presentation>')
    content = ('<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
               'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
               'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
               'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
               'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" office:version="1.2">'
               f'<office:body>{body}</office:body></office:document-content>')
    manifest = ('<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                f'<manifest:file-entry manifest:full-path="/" manifest:media-type="{pkg}"/>'
                '<manifest:file-entry manifest:full-path="content.xml" manifest:media-type="text/xml"/>'
                '</manifest:manifest>')
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w') as z:
        z.writestr('mimetype', pkg)
        z.writestr('content.xml', content)
        z.writestr('META-INF/manifest.xml', manifest)
    return output.getvalue()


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
    for kind, codec in {'flac':'flac','mp3':'libmp3lame','ogg':'libvorbis','aac':'aac','m4a':'aac'}.items():
        run_tool('ffmpeg','-v','error','-i',str(folder / WAV),'-c:a',codec,str(folder / f'sample.{kind}'))
    for kind, (codec, acodec) in {'mp4':('libx264','aac'),'mkv':('libx264','aac'),'mov':('libx264','aac'),
                                 'webm':('libvpx-vp9','libopus'),'avi':('mpeg4','libmp3lame')}.items():
        run_tool('ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=64x48:r=10:d=0.5',
                 '-i',str(folder / WAV),'-shortest','-c:v',codec,'-threads','1','-c:a',acodec,str(folder / f'sample.{kind}'))
    run_tool('ffmpeg','-v','error','-f','lavfi','-i','color=blue:s=64x48:r=10:d=0.5',
             '-c:v','libx264','-threads','1',str(folder / 'silent.mp4'))
    for kind in ('odt','ods','odp'):
        (folder / f'sample.{kind}').write_bytes(office_seed(kind))
    for spec in ('doc/odt/MS Word 97', 'docx/odt/Office Open XML Text', 'xls/ods/MS Excel 97',
                 'xlsx/ods/Calc MS Excel 2007 XML', 'ppt/odp/MS PowerPoint 97', 'pptx/odp/Impress MS PowerPoint 2007 XML'):
        extension, source, filter_name = spec.split('/')
        run_tool('env', f'HOME={folder}', 'libreoffice', f'-env:UserInstallation={(folder / "profile").as_uri()}', '--headless',
                 '--convert-to', f'{extension}:{filter_name}', '--outdir', str(folder), str(folder / f'sample.{source}'))
    pdf = PdfWriter()
    pdf.add_blank_page(width=144, height=144)
    with (folder / 'sample.pdf').open('wb') as out:
        pdf.write(out)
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
            elif kind == 'zip':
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
    for edge in (*DIRECT_EDGES, PDF_RENDER):
        execute(lifetime, base, canonical[edge.source], (edge.operation,edge.source,edge.destination))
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
