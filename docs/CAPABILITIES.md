# Capability registry

The directed graph declares 141 general direct conversion pairs, including the existing 123, plus a PDF-to-PNG ZIP edge. Metadata removal and ordered PDF merge are standalone operations; merge takes multiple inputs and is not a single-file edge. No implicit multi-step search is enabled.

Each stable `source.to.destination` ID identifies an edge. The registry publishes engine IDs, runtime requirements, MIME and extension aliases, identification and output checks, required media tracks, behavior, known fidelity limits, and status. The `verified` status on established edges refers to the previously qualified direct coverage; fresh candidate evidence is recorded per revision and platform. Exact installed codec and layout variants still require fixtures. Experimental and planned status values do not add implicit edges.

| Engine | Formats and behavior |
|---|---|
| `images.pillow` | JPEG, PNG, WebP, BMP, GIF, TIFF, HEIC/HEIF; one frame or page. HEIC is input-only. The table below describes the nine additional formats. |
| `media.ffmpeg` | MP3, WAV, FLAC, OGG, M4A, AAC, MP4, MKV, MOV, WebM, AVI. Keeps only the selected first tracks; attached covers do not count as video. Audio-only ISO MP4 is identified as M4A; codec/container mismatches can be unsupported even when the extension is familiar. |
| `office.libreoffice` | DOC, DOCX, ODT, XLS, XLSX, PPT, PPTX to PDF. Office layout and editability may change. Macro-enabled OOXML variants are unsupported. In the mandatory sandbox, the same installed LibreOffice engine exports through its library API, with a private profile and macro execution disabled, avoiding a shared launcher IPC socket. |
| `pdf.pypdf`, `pdf.poppler` | PDF pages can be merged or rasterized. Encrypted PDFs are not accepted. Rasterization loses searchable text and interactive features. |

ZIP limits are 2,048 central entries, 2 MiB of central directory, and 256 KiB per inspected XML declaration. ZIP64 packages, general archives, macro-enabled OOXML variants, and arbitrary office-like containers are outside this milestone. An 8 KiB signature sample, a 15-second default identification deadline, capped FFprobe packet-analysis settings, and the existing worker resource boundary keep intake bounded. OLE probing checks encryption markers where available; an unrecognized legacy protection variant may fail only in conversion.

The new lightweight OLE directory reader uses the pinned [olefile 0.47](https://pypi.org/project/olefile/). Media probes use limits from the [FFmpeg format options](https://www.ffmpeg.org/ffmpeg-formats.html) under the existing network-restricted worker boundary.

## Advanced image formats

Each bidirectional format below has exactly two new routes, to and from PNG. Other conversion paths require a separate user action. Format identification uses file bytes, including distinct PBM, PGM, and PPM magic values. JPEG 2000 input accepts a boxed JP2 file or a raw codestream. JPEG 2000 output is always boxed JP2.

| Format | Direction and constraints |
|---|---|
| AVIF | Bidirectional with the Pillow AVIF codec. One 8-bit RGB/RGBA image with lossy color compression. Frame selection is available for animated input. |
| HEIC/HEIF | Input-only in the registry. The inventory exercises the x265 encoder exposed by pillow-heif. HEIC output is experimental pending resource, profile, bit-depth and fidelity qualification. |
| ICO | Bidirectional. Extracts the largest representation from input. Output pads to a transparent square and embeds supported sizes from 16 through 256 pixels. CUR is outside scope. |
| TGA | Bidirectional for true-color 24/32-bit input, uncompressed or RLE. Output is uncompressed and can carry alpha. Paletted and grayscale TGA input are outside scope. |
| JPEG 2000 | Bidirectional with OpenJPEG. Output is 8-bit RGB/RGBA lossless JP2. Original bit depth and color profiles are outside the preservation guarantee. |
| PCX | Bidirectional. Writes 8-bit per channel RGB with no alpha. |
| PBM | Bidirectional. Writes a binary 1-bit bitmap with grayscale thresholding and dithering. |
| PGM | Bidirectional. Writes binary 8-bit grayscale. Higher-precision PGM input can preserve unsigned grayscale precision when converted to PNG. |
| PPM | Bidirectional. Writes binary 8-bit per channel RGB and omits alpha. |
| QOI | Bidirectional. Lossless 8-bit RGB/RGBA. |
| SGI, DDS | The inventory probes simple round trips. Their variants and container semantics are outside the supported registry. |

The status and availability of an installed codec are reported per edge. The two native job reports record the actual wheel features and round trips. A decoded image is checked for geometry, frame count and, for ICO, embedded sizes before it is returned. The [005A qualification notes](005a-advanced-images.md) describe the shared color, metadata and image bounds.