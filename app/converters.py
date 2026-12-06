"""Worker-side dispatch. Only the capability graph selects a conversion adapter."""
from __future__ import annotations

import json
from pathlib import Path

from . import config
from .adapters.identification import identify
from .image_options import validate_options
from .registry import BY_PAIR, ENGINES, STANDALONE_ENGINES


def same_content(path: Path, expected: str) -> dict:
    detected = identify(path)
    if detected["status"] != "identified" or detected["format"] != expected:
        raise ValueError("File content did not match the selected format")
    return detected["characteristics"]


def run_operation(operation: str, job: Path, extension: str, output: str, *, retained: Path | None = None,
                  options: dict | None = None) -> None:
    if operation == "identify":
        detected = identify(retained if retained is not None else job / "input-0.upload")
        (job / "identification.json").write_text(json.dumps(detected), encoding="utf-8")
        return

    source = retained if retained is not None else job / f"input-0.{extension}"
    destination = job / f"output.{output}"
    if operation == "convert":
        edge = BY_PAIR.get((extension, output))
        characteristics = same_content(source, extension)
        if edge is None or edge.operation != operation or not edge.usable(characteristics):
            raise ValueError("Unsupported conversion")
        options = validate_options(edge.options, options or {}, characteristics)
        adapter = ENGINES[edge.engine].load()
        if retained is not None and edge.engine == "media.ffmpeg":
            adapter.convert(source, destination, extension, output, report_progress=True)
        elif edge.engine == "images.pillow":
            adapter.convert(source, destination, extension, output, options=options)
        else:
            adapter.convert(source, destination, extension, output)
        features = same_content(destination, output)
        if edge.engine == "office.libreoffice" and features.get("linked_media"):
            raise ValueError("Office output contains linked media")
        if edge.engine == "media.ffmpeg" and not all(features.get(key) is True for key in edge.requires):
            raise ValueError("Output does not contain the expected tracks")
    elif operation in STANDALONE_ENGINES:
        engine = ENGINES[STANDALONE_ENGINES[operation]]
        if not engine.available:
            raise ValueError("Conversion adapter unavailable")
        adapter = engine.load()
        if operation == "strip-metadata":
            same_content(source, extension)
            adapter.strip_image_metadata(source, destination)
            same_content(destination, output)
        elif operation == "merge-pdf":
            if retained is not None:
                raise ValueError("Merge requires multiple inputs")
            files = sorted(job.glob("input-*.pdf"), key=lambda p: int(p.stem.split("-")[1]))
            for file in files:
                same_content(file, "pdf")
            adapter.merge_pdfs(files, destination)
            same_content(destination, "pdf")
        elif operation == "pdf-to-images":
            same_content(source, "pdf")
            adapter.render_pdf(source, destination)
    else:
        raise ValueError("Unsupported operation")
    if not 0 < destination.stat().st_size <= config.MAX_OUTPUT_MB * config.MIB:
        raise ValueError("Output exceeds the configured size limit")
