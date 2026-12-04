# Capability registry

The directed graph declares the existing 123 general direct conversion pairs and a PDF-to-PNG ZIP edge. Metadata removal and ordered PDF merge are standalone operations; merge takes multiple inputs and is not a single-file edge. No implicit multi-step search is enabled.

Each stable `source.to.destination` ID identifies an edge. The registry publishes engine IDs, runtime requirements, MIME and extension aliases, identification and output checks, required media tracks, behavior, known fidelity limits, and status. The `verified` status on established edges refers to the previously qualified direct coverage; fresh candidate evidence is recorded per revision and platform. Exact installed codec and layout variants still require fixtures. Experimental and planned status values do not add implicit edges.

| Engine | Formats and behavior |
|---|---|
| `images.pillow` | JPEG, PNG, WebP, BMP, GIF, TIFF, HEIC/HEIF; one frame or page. HEIC is input-only. |
| `media.ffmpeg` | MP3, WAV, FLAC, OGG, M4A, AAC, MP4, MKV, MOV, WebM, AVI. Keeps only the selected first tracks; attached covers do not count as video. Audio-only ISO MP4 is identified as M4A; codec/container mismatches can be unsupported even when the extension is familiar. |
| `office.libreoffice` | DOC, DOCX, ODT, XLS, XLSX, PPT, PPTX to PDF. Office layout and editability may change. Macro-enabled OOXML variants are unsupported. In the mandatory sandbox, the same installed LibreOffice engine exports through its library API, with a private profile and macro execution disabled, avoiding a shared launcher IPC socket. |
| `pdf.pypdf`, `pdf.poppler` | PDF pages can be merged or rasterized. Encrypted PDFs are not accepted. Rasterization loses searchable text and interactive features. |

ZIP limits are 2,048 central entries, 2 MiB of central directory, and 256 KiB per inspected XML declaration. ZIP64 packages, general archives, macro-enabled OOXML variants, and arbitrary office-like containers are outside this milestone. An 8 KiB signature sample, a 15-second default identification deadline, capped FFprobe packet-analysis settings, and the existing worker resource boundary keep intake bounded. OLE probing checks encryption markers where available; an unrecognized legacy protection variant may fail only in conversion.

The new lightweight OLE directory reader uses the pinned [olefile 0.47](https://pypi.org/project/olefile/). Media probes use limits from the [FFmpeg format options](https://www.ffmpeg.org/ffmpeg-formats.html) under the existing network-restricted worker boundary.
