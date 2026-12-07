# Convert-A-Tron

A privacy-focused file converter for Docker, Dockge, and NAS platforms. Drop in a file to identify its content and see compatible outputs and fidelity notes. Dedicated converter pages are also available. Uploads are processed in your own container.

## Supported conversions

| Input | Direct outputs |
|---|---|
| JPG/JPEG, PNG, WebP, BMP, GIF, TIFF/TIF | Other formats in the same image group |
| HEIC/HEIF/HIF | JPG, PNG, WebP, BMP, GIF, TIFF |
| MP3, WAV, FLAC, OGG, M4A, AAC | Other formats in the audio group |
| MP4, MKV, MOV, WebM, AVI | Other formats in the video group, or extract audio to a format in the audio group |
| DOC, DOCX, ODT, RTF | Other text document formats in this group, PDF |
| XLS, XLSX, ODS | Other spreadsheet formats in this group, PDF |
| PPT, PPTX, ODP | Other presentation formats in this group, PDF |
| PDF | Merge PDFs in selection order or render pages to a PNG ZIP |

The app also offers image metadata removal. Single-image conversions default to the first frame or page. Selected routes support explicit frame selection or sequence preservation. Video outputs retain the first video stream and, when present, the first audio stream. Audio extraction requires an audio stream. Transcoding, Office conversion, and image conversion can change fidelity or discard content. Exact implemented choices and aliases are exposed at `/api/capabilities`. The qualification workflow records which operations passed for each candidate.

## Run locally or on a private server

For development builds, clone the repo and run `docker compose up -d --build` from the checkout. Open `http://localhost:8080` on the Docker host or use its private IP on your LAN. Stop the stack with `docker compose down`.

For Dockge, create a lowercase `convert-a-tron` stack and paste [compose.dockge.yml](compose.dockge.yml) into the editor. Set `CONVERT_A_TRON_IMAGE` to an owner-approved immutable image reference such as `ghcr.io/endless1233214/convert-a-tron@sha256:<index-digest>`. Set `CONVERT_A_TRON_PORT` if port 8080 is occupied. To roll back, select a previously approved, security-fixed digest with a compatible storage layout. [Qualification and rollback](docs/RELEASE.md)

For a dedicated, administrator-verified disk scratch mount use [compose.disk.yml](compose.disk.yml). The standard Linux image requires Landlock ABI 3+ for conversion. See [disposable deployment qualification](docs/DEPLOYMENT.md) for both profiles and lifecycle testing instructions.

On a Docker-based TrueNAS release, use **Apps → Discover → Install via YAML** with the same image-based Compose file. Replace variable references with explicit values if your installation has no Compose `.env` file. Keep the writable `/data` mount dedicated to this app. With a host path, grant UID/GID 568 access and confirm the filesystem supports directory locking. Formal Community Apps inclusion is a project objective. [TrueNAS custom apps](https://apps.truenas.com/managing-apps/installing-custom-apps/) · [Catalog roadmap](docs/ROADMAP.md)

## Opt-in batch conversion

On a dedicated, trusted HTTPS hostname the queue accepts multiple files in one upload, identifies them in the background and offers compatible outputs with fidelity notes. The batch history shows each file independently, with cancellation, a single authorized retry after interruption, and native downloads until the result deadline. [Queue deployment and API](docs/004b-4-batch-workflow.md)

## Resource limits and retention

Limits marked MiB use 1,048,576 bytes per MiB. Set environment variables through the stack or container settings. Dockge's example exposes the most common controls.

| Variable | Default | Purpose |
|---|---:|---|
| `MAX_UPLOAD_MB` | 500 | MiB per uploaded file |
| `MAX_REQUEST_MB` | Upload limit + 12 | MiB for the entire multipart request, including headers |
| `MAX_FILES` | 8 | Files per PDF merge |
| `MAX_CONCURRENT_JOBS` | 1 | Active worker subprocesses per API process |
| `MAX_UPLOAD_REQUESTS` | Concurrent job setting | In-flight upload and direct request count |
| `MAX_STAGED_UPLOADS` | 2 | Retained upload count, separate from worker slots |
| `MAX_STAGED_MB` | Per-file limit × staged count | Aggregate retained input MiB |
| `UPLOAD_TIMEOUT_SECONDS` | 300 | Multipart intake deadline |
| `CONVERSION_TIMEOUT_SECONDS` | 180 | Worker wall-clock and per-process CPU limits |
| `IDENTIFICATION_TIMEOUT_SECONDS` | 15 | Probe deadline, capped at the conversion deadline |
| `STAGED_UPLOAD_TTL_SECONDS` | 120 | One-use staged upload deadline, capped by job retention |
| `WORKER_MEMORY_MB` | 1536 | Linux worker and descendant per-process address-space limit, MiB |
| `MAX_OUTPUT_MB` | 512 | Output and per-worker-file size limit, MiB |
| `MAX_IMAGE_PIXELS` | 40000000 | Maximum pixels per decoded input image |
| `MAX_PDF_PAGES` | 50 | PDF merge or rendering pages and accepted Office output pages |
| `JOB_TTL_MINUTES` | 60 | Inactive job lifetime |
| `JOB_SWEEP_SECONDS` | 60 | Sweep interval after startup |

Completed or failed jobs are removed as the request ends. Retained uploads consume staged storage, not worker slots, until conversion, cancellation or expiry. A download holds the job lock while streaming. Disk mode writes multipart file bytes directly into the job; the legacy and tmpfs modes spool large multipart parts before staging. A plain named volume is not an enforceable quota. See [scratch budgets and quota-backed deployment](docs/RESOURCE-LIMITS.md).

## Security and privacy

The app disables telemetry and ships with no accounts or application authentication. Keep it on a trusted private network. Direct public exposure requires authentication, TLS, and a trusted reverse proxy with upload and rate limits.

The container uses UID/GID 568, a read-only root filesystem, no-new-privileges, dropped capabilities, and dedicated scratch storage. Linux workers apply process limits and deny network sockets by default. Worker and API processes still share a container. [Trust boundaries](docs/ARCHITECTURE.md) · [Security reporting](SECURITY.md)

## API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/convert/{input_format}` | Open a format-specific converter page |
| POST | `/api/convert` | Upload multipart `file` and `output_format` fields |
| POST | `/api/identify` | Upload once, inspect content and stage compatible files |
| POST | `/api/staged/convert` | Consume an authorized lease and download the result |
| DELETE | `/api/staged` | Cancel an authorized retained upload |
| POST | `/api/strip-metadata` | Upload an image as multipart `file` |
| POST | `/api/merge-pdf` | Upload multiple PDF parts named `files` |
| POST | `/api/pdf-to-images` | Upload a PDF as multipart `file` |
| GET | `/api/capabilities` | Read implemented formats, outputs, and upload limits |
| GET | `/health` | Check application health |

[API details](docs/API.md) · [Conversion capability registry](docs/CAPABILITIES.md)

## Development

Use Python 3.11 or newer in a virtual environment and install `requirements-dev.txt`. Run `python -m pytest -q`. The Docker image supplies FFmpeg, Poppler, LibreOffice, and Linux libseccomp. Local development outside Linux exercises application behavior without the production Linux isolation boundary. Use `uvicorn app.main:app --reload --port 8080` for the local UI. API documentation is available at `/docs` and health at `/health`.

See [Architecture](docs/ARCHITECTURE.md), [Roadmap](docs/ROADMAP.md), and [Release qualification](docs/RELEASE.md) for project and owner approval boundaries.

## Contributing

Issues, bug reports, feature requests, and pull requests are welcome. For a conversion problem, include the input and output formats, a benign reproduction, relevant sanitized logs, and the operating system and image version. Follow the [security policy](SECURITY.md) for vulnerability reports.

See the [license](LICENSE) for usage and distribution terms.
