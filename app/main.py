from __future__ import annotations

import errno
import asyncio
import sys
from dataclasses import asdict
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import parse_qs

import anyio
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect

from . import config
from .archive_formats import ARCHIVES, output_suffix
from .execution import convert_job, worker_slot
from .formats import CATEGORIES, FORMATS, INPUT_FORMATS, OUTPUT_LABELS
from .image_formats import ADVANCED_IMAGES
from .image_options import parse_options
from .jobs import JobAdmission, periodic_sweep, sweep_jobs
from .registry import (BY_PAIR, CATEGORY_ENGINE, EDGES, ENGINES, INPUT_IDS, STANDALONE_ENGINES,
                       available_outputs, canonical_output, mime_types, name_hint, options_for, public_edge)
from .landlock import prctl
from .queue_api import HEADERS as QUEUE_HEADERS, QueueBoundary, queue_lifespan, router as queue_router
from .queue_store import MAX_OWNER_JOBS
from .staged import StagedUploads, owner_cookie
from .storage import Storage
from .uploads import files_for, parse_upload, stage_uploads, upload_name
from .worker_result import download, load_identification


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage = app.state.storage = Storage()
    stages = app.state.staged = StagedUploads(storage)
    app.state.workers = anyio.CapacityLimiter(config.MAX_CONCURRENT_JOBS)
    if sys.platform == "linux" and config.REQUIRE_WORKER_ISOLATION:
        prctl(4, 0)  # No same-UID worker access to service process memory or environment.
    storage.start()
    try:
        await anyio.to_thread.run_sync(lambda: sweep_jobs(orphaned=storage.lock is not None))
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(periodic_sweep)
            tasks.start_soon(stages.periodic)
            try:
                async with queue_lifespan(app):
                    yield
            finally:
                tasks.cancel_scope.cancel()
    finally:
        with anyio.CancelScope(shield=True):
            try:
                await stages.sweep(all_leases=True)
            finally:
                storage.close()


app = FastAPI(
    title=config.APP_NAME,
    version="0.3.0",
    lifespan=lifespan,
    telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
)
app.add_middleware(JobAdmission)
app.add_middleware(QueueBoundary)
app.include_router(queue_router)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

TEMPLATES_DIR = Path(__file__).parent / "templates"


@app.exception_handler(OSError)
async def storage_error(request: Request, exc: OSError):
    if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
        return JSONResponse({"detail": "Temporary storage capacity reached"}, status_code=507)
    return JSONResponse({"detail": "Temporary file operation failed"}, status_code=500)


def render_template(name: str, **context: str) -> str:
    template = Template((TEMPLATES_DIR / name).read_text(encoding="utf-8"))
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
def index(request: Request) -> Response:
    if getattr(request.app.state, "queue", None) is not None:
        return HTMLResponse(render_template("batch.html", max_files=str(MAX_OWNER_JOBS),
                                            max_file=str(config.MAX_UPLOAD_MB),
                                            max_request=str(config.MAX_REQUEST_MB),
                                            upload_timeout=str(config.UPLOAD_TIMEOUT_SECONDS)),
                            headers=QUEUE_HEADERS | {
                                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
                                "Referrer-Policy": "no-referrer",
                            })
    sections = []
    for category in CATEGORIES:
        cards = []
        for spec in FORMATS.values():
            if spec.category != category or (spec.slug in (ADVANCED_IMAGES.keys() | ARCHIVES.keys()) and not available_outputs(spec.slug)):
                continue
            cards.append(
                f'<a class="format-card" href="/convert/{spec.slug}">'
                f'<span class="format-icon">.{escape(spec.slug)}</span>'
                f'<span><strong>{escape(spec.label)}</strong><small>{escape(spec.description)}</small></span>'
                '<span class="arrow" aria-hidden="true">→</span></a>'
            )
        if not cards:
            continue
        sections.append(
            f'<section class="format-section" id="{category.lower()}"><div class="section-heading"><h2>{escape(category)}</h2>'
            f'<span>{len(cards)} formats</span></div><div class="format-grid">{"".join(cards)}</div></section>'
        )
    return HTMLResponse(render_template("index.html", format_sections="".join(sections),
                                        archive_nav='<a href="#archives">Archives</a>' if available_outputs("tar") else ""))


@app.get("/convert/{input_format}", response_class=HTMLResponse)
def converter_page(input_format: str) -> str:
    spec = INPUT_FORMATS.get(input_format.lower())
    if spec is None or (spec.slug in (ADVANCED_IMAGES.keys() | ARCHIVES.keys()) and not available_outputs(spec.slug)):
        raise HTTPException(404, "That input format is not supported")
    options = "".join(
        f'<option value="{escape(output)}">{escape(OUTPUT_LABELS[output])}</option>' for output in available_outputs(spec.slug)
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
            "Archives": "Repacking accepts safe regular files and directories within the archive limits.",
        }.get(spec.category, "")),
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": config.APP_NAME}


OUTPUTS = {edge.destination for edge in EDGES}
IDENTIFICATION_ERRORS = {
    "unknown": "File content was not recognized.",
    "ambiguous": "The file matches more than one format and cannot be routed safely.",
    "unsupported": "The file or its contents are not supported within the configured limits.",
    "malformed": "File content was malformed or could not be read safely.",
    "encrypted": "Encrypted files are not supported. Decrypt locally before uploading.",
    "unavailable": "The identification engine is unavailable.",
}


@app.get("/api/capabilities")
def capabilities() -> dict:
    return {
        "privacy": {"third_party_uploads": False, "telemetry": False, "job_ttl_minutes": config.JOB_TTL_MINUTES},
        "max_upload_mb": config.MAX_UPLOAD_MB,
        "max_request_mb": config.MAX_REQUEST_MB,
        "max_files": config.MAX_FILES,
        "max_concurrent_jobs": config.MAX_CONCURRENT_JOBS,
        "max_upload_requests": config.MAX_UPLOAD_REQUESTS,
        "max_staged_uploads": config.MAX_STAGED_UPLOADS,
        "max_staged_mb": config.MAX_STAGED_MB,
        "scratch_mode": config.SCRATCH_MODE,
        "operations": ["convert", *STANDALONE_ENGINES, "identify", "convert-staged", "cancel-staged"],
        "input_formats": list(FORMATS),
        "conversions": {spec.slug: {"extensions": spec.extensions, "outputs": available_outputs(spec.slug), "status": "implemented"}
                        for spec in FORMATS.values()},
        "formats": {key: {"output_suffix": output_suffix(key),"extensions": FORMATS[key].extensions if key in FORMATS else (key,),
                          "mimes": mime_types(key), "label": FORMATS[key].label if key in FORMATS else "PDF"}
                    for key in INPUT_IDS},
        "engines": {key: dict(asdict(engine), available=engine.available) for key, engine in ENGINES.items()},
        "edges": [public_edge(edge) for edge in EDGES],
        "staged_upload_ttl_seconds": config.STAGED_UPLOAD_TTL_SECONDS,
    }


def warning_for(extension: str, detected: dict) -> str | None:
    if detected["format"] and extension and name_hint(extension) != detected["format"]:
        return "Filename extension does not match detected content."
    return None


def download_headers(warning: str | None = None) -> dict:
    headers = {"Cache-Control": "no-store"}
    if warning:
        headers["X-Convert-A-Tron-Warning"] = warning
    return headers


async def identify_job(request: Request, job) -> dict:
    await convert_job(request, job, "identify", "upload", "json")
    return await anyio.to_thread.run_sync(load_identification, job)


def validate_detected(detected: dict) -> str:
    if detected["status"] != "identified":
        raise HTTPException(422, IDENTIFICATION_ERRORS.get(detected["status"], "File content could not be identified."))
    return detected["format"]


def edge_settings(edge, raw: str, characteristics: dict) -> dict:
    try:
        return edge.validate_options(parse_options(raw), characteristics)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def run_direct_edge(request: Request, job, detected: dict, output: str, stem: str, warning: str | None,
                          *, borrowed: bool = False, raw_options: str = ""):
    source = validate_detected(detected)
    edge = BY_PAIR.get((source, output))
    if edge is None or not edge.usable(detected["characteristics"]):
        raise HTTPException(400, "This output is not available for the detected file and its tracks.")
    settings = edge_settings(edge, raw_options, detected["characteristics"])
    (job.path / "input-0.upload").rename(job.path / f"input-0.{source}")
    await convert_job(request, job, edge.operation, source, edge.destination, borrowed=borrowed, options=settings)
    return download(job, output, f"{stem}.{output_suffix(output)}", download_headers(warning))


@app.post("/api/identify", openapi_extra=upload_schema())
async def identify_upload(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1)
        stem, extension = upload_name(uploads[0])
        job = await stage_uploads(request, uploads, ["upload"])
    detected = await identify_job(request, job)
    format_id = detected["format"]
    warning = warning_for(extension, detected)
    choices = options_for(format_id, detected["characteristics"]) if detected["status"] == "identified" else []
    payload = {**detected, "warning": warning, "options": [
        dict(public_edge(edge, detected["characteristics"]), label="PNG pages (ZIP)" if edge.operation == "pdf-to-images" else OUTPUT_LABELS[edge.destination]) for edge in choices
    ]}
    headers = {"Cache-Control": "no-store"}
    if not choices:
        payload["detail"] = IDENTIFICATION_ERRORS.get(detected["status"], "No available output for this file and its tracks.")
        return JSONResponse(payload, headers=headers)
    token, owner = request.app.state.staged.create(request, job, stem, detected, warning)
    response = JSONResponse({**payload, "upload_token": token,
                             "expires_in": config.STAGED_UPLOAD_TTL_SECONDS}, headers=headers)
    response.set_cookie(owner_cookie(token), owner, max_age=config.STAGED_UPLOAD_TTL_SECONDS + 30,
                        httponly=True, secure=request.url.scheme == "https", samesite="strict", path="/api/staged")
    return response


async def native_download_form(request: Request) -> tuple[str | None, str, str]:
    if request.headers.get("content-type", "").partition(";")[0].lower() != "application/x-www-form-urlencoded":
        return None, request.headers.get("x-conversion-output", ""), request.headers.get("x-conversion-options", "")
    raw = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 1024:
                    raise ValueError("Request too large")
                raw.extend(chunk)
        fields = parse_qs(raw.decode("ascii"), max_num_fields=3, strict_parsing=True)
        if (not {"upload_token", "output"} <= fields.keys() <= {"upload_token", "output", "options"}
                or any(len(values) != 1 for values in fields.values())):
            raise ValueError("Unexpected fields")
    except (ValueError, TimeoutError, ClientDisconnect):
        raise HTTPException(400, "Invalid download form") from None
    return fields["upload_token"][0], fields["output"][0], fields.get("options", [""])[0]


@app.post("/api/staged/convert")
async def convert_staged(request: Request):
    stages = request.app.state.staged
    form_token, requested, raw_options = await native_download_form(request)
    token, lease = stages.authorized(request, form_token)
    async with worker_slot(request):
        output = canonical_output(requested)
        characteristics = lease.detected["characteristics"]
        edge = BY_PAIR.get((lease.detected["format"], output))
        if edge is None or not edge.usable(characteristics):
            raise HTTPException(400, "This output is not available for the detected file and its tracks.")
        edge_settings(edge, raw_options, characteristics)
        stages.claim(request, token, conversion=True)
        result = await run_direct_edge(request, lease.job, lease.detected, output, lease.stem, lease.warning,
                                       borrowed=True, raw_options=raw_options)
    result.delete_cookie(owner_cookie(token), path="/api/staged")
    return result


@app.delete("/api/staged", status_code=204)
async def cancel_staged(request: Request):
    stages = request.app.state.staged
    token, _ = stages.authorized(request)
    stages.claim(request, token)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(owner_cookie(token), path="/api/staged")
    return response


@app.post("/api/convert", openapi_extra=upload_schema(output=True))
async def convert(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1, output_field=True)
        stem, extension = upload_name(uploads[0])
        outputs = form.getlist("output_format")
        if len(outputs) != 1 or not isinstance(outputs[0], str):
            raise HTTPException(400, "Choose one output format")
        output = canonical_output(outputs[0])
        if output not in OUTPUTS:
            raise HTTPException(400, "Unsupported output format")
        job = await stage_uploads(request, uploads, ["upload"])
    detected = await identify_job(request, job)
    return await run_direct_edge(request, job, detected, output, stem, warning_for(extension, detected),
                                 raw_options=request.headers.get("x-conversion-options", ""))


@app.post("/api/strip-metadata", openapi_extra=upload_schema())
async def strip_metadata(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1)
        stem, extension = upload_name(uploads[0])
        job = await stage_uploads(request, uploads, ["upload"])
    detected = await identify_job(request, job)
    source = validate_detected(detected)
    if (source not in FORMATS or source in ADVANCED_IMAGES
            or CATEGORY_ENGINE[FORMATS[source].category] != "images.pillow"):
        raise HTTPException(400, "Choose a supported image")
    (job.path / "input-0.upload").rename(job.path / f"input-0.{source}")
    await convert_job(request, job, "strip-metadata", source, source)
    return download(job, source, f"{stem}-clean.{source}", download_headers(warning_for(extension, detected)))


@app.post("/api/merge-pdf", openapi_extra=upload_schema(multiple=True))
async def merge_pdf(request: Request):
    async with parse_upload(request, config.MAX_FILES) as form:
        uploads = files_for(form, "files", 2, config.MAX_FILES)
        mismatch = any(ext and ext != "pdf" for _, ext in map(upload_name, uploads))
        job = await stage_uploads(request, uploads, ["pdf"] * len(uploads))
    await convert_job(request, job, "merge-pdf", "pdf", "pdf")
    return download(job, "pdf", "merged.pdf",
                    download_headers("Filename extension does not match detected PDF content." if mismatch else None))


@app.post("/api/pdf-to-images", openapi_extra=upload_schema())
async def pdf_images(request: Request):
    async with parse_upload(request, 1) as form:
        uploads = files_for(form, "file", 1, 1)
        _, extension = upload_name(uploads[0])
        job = await stage_uploads(request, uploads, ["pdf"])
    await convert_job(request, job, "pdf-to-images", "pdf", "zip")
    return download(job, "zip", "pdf-images.zip",
                    download_headers("Filename extension does not match detected PDF content."
                                     if extension and extension != "pdf" else None))
