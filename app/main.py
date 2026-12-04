from __future__ import annotations

from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from string import Template

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .execution import convert_job
from .formats import CATEGORIES, FORMATS, INPUT_FORMATS, OUTPUT_LABELS, conversion_for
from .jobs import JobAdmission, periodic_sweep, sweep_jobs
from .uploads import files_for, parse_upload, stage_uploads, upload_name


@asynccontextmanager
async def lifespan(app: FastAPI):
    await anyio.to_thread.run_sync(sweep_jobs)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(periodic_sweep)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()


app = FastAPI(
    title=config.APP_NAME,
    version="0.3.0",
    lifespan=lifespan,
    telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
)
app.add_middleware(JobAdmission)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

TEMPLATES_DIR = Path(__file__).parent / "templates"


def render_template(name: str, **context: str) -> str:
    template = Template((TEMPLATES_DIR / name).read_text())
    return template.safe_substitute(context)


def upload_schema(*, multiple: bool = False, output: bool = False) -> dict:
    """Describe the manually bounded multipart routes in OpenAPI."""
    file = {"type": "string", "format": "binary"}
    properties = {"files": {"type": "array", "items": file}} if multiple else {"file": file}
    if output:
        properties["output_format"] = {"type": "string"}
    schema = {"type": "object", "properties": properties, "required": list(properties)}
    return {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": schema}}}}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    sections = []
    for category in CATEGORIES:
        cards = []
        for spec in FORMATS.values():
            if spec.category != category:
                continue
            cards.append(
                f'<a class="format-card" href="/convert/{spec.slug}">'
                f'<span class="format-icon">.{escape(spec.slug)}</span>'
                f'<span><strong>{escape(spec.label)}</strong><small>{escape(spec.description)}</small></span>'
                '<span class="arrow" aria-hidden="true">→</span></a>'
            )
        sections.append(
            f'<section class="format-section" id="{category.lower()}"><div class="section-heading"><h2>{escape(category)}</h2>'
            f'<span>{len(cards)} formats</span></div><div class="format-grid">{"".join(cards)}</div></section>'
        )
    return render_template("index.html", format_sections="".join(sections))


@app.get("/convert/{input_format}", response_class=HTMLResponse)
def converter_page(input_format: str) -> str:
    spec = INPUT_FORMATS.get(input_format.lower())
    if spec is None:
        raise HTTPException(404, "That input format is not supported")
    options = "".join(
        f'<option value="{escape(output)}">{escape(OUTPUT_LABELS[output])}</option>' for output in spec.outputs
    )
    return render_template(
        "convert.html",
        format_slug=escape(spec.slug),
        format_label=escape(spec.label),
        category=escape(spec.category),
        description=escape(spec.description),
        accept=escape(spec.accept),
        output_options=options,
        conversion_note=escape({
            "Images": "Animated and multi-page inputs produce a single image.",
            "Video": "Audio extraction requires an audio track. Video outputs keep the first video and audio tracks.",
        }.get(spec.category, "")),
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": config.APP_NAME}


@app.get("/api/capabilities")
def capabilities() -> dict:
    return {
        "privacy": {"third_party_uploads": False, "telemetry": False, "job_ttl_minutes": config.JOB_TTL_MINUTES},
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "max_request_mb": config.MAX_REQUEST_MB,
        "max_files": config.MAX_FILES,
        "max_concurrent_jobs": config.MAX_CONCURRENT_JOBS,
        "operations": ["convert", "strip-metadata", "merge-pdf", "pdf-to-images"],
        "input_formats": list(FORMATS),
        "conversions": {spec.slug: {"extensions": spec.extensions, "outputs": spec.outputs, "status": "implemented"}
                        for spec in FORMATS.values()},
    }


@app.post("/api/convert", openapi_extra=upload_schema(output=True))
async def convert(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1, output_field=True)
        stem, extension = upload_name(uploads[0])
        output = form.get("output_format")
        if not isinstance(output, str):
            raise HTTPException(400, "Choose an output format")
        try:
            _, output = conversion_for(extension, output)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        job = await stage_uploads(request, uploads, [extension])
    await convert_job(request, job, "convert", extension, output)
    return FileResponse(job.path / f"output.{output}", filename=f"{stem}.{output}")


@app.post("/api/strip-metadata", openapi_extra=upload_schema())
async def strip_metadata(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1)
        stem, extension = upload_name(uploads[0])
        spec = INPUT_FORMATS.get(extension)
        if spec is None or spec.category != "Images":
            raise HTTPException(400, "Choose a supported image")
        job = await stage_uploads(request, uploads, [extension])
    await convert_job(request, job, "strip-metadata", extension, extension)
    return FileResponse(job.path / f"output.{extension}", filename=f"{stem}-clean.{extension}")


@app.post("/api/merge-pdf", openapi_extra=upload_schema(multiple=True))
async def merge_pdf(request: Request):
    async with parse_upload(request, config.MAX_FILES) as form:
        uploads = files_for(form, "files", 2, config.MAX_FILES)
        if any(upload_name(upload)[1] != "pdf" for upload in uploads):
            raise HTTPException(400, "Choose PDF files")
        job = await stage_uploads(request, uploads, ["pdf"] * len(uploads))
    await convert_job(request, job, "merge-pdf", "pdf", "pdf")
    return FileResponse(job.path / "output.pdf", filename="merged.pdf")


@app.post("/api/pdf-to-images", openapi_extra=upload_schema())
async def pdf_images(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1)
        if upload_name(uploads[0])[1] != "pdf":
            raise HTTPException(400, "Choose a PDF file")
        job = await stage_uploads(request, uploads, ["pdf"])
    await convert_job(request, job, "pdf-to-images", "pdf", "zip")
    return FileResponse(job.path / "output.zip", filename="pdf-images.zip")
