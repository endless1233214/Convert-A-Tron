# Capability registry

The registry recognizes 54 input formats, including PDF. The 555 general direct edges comprise 241 image edges, 254 media edges, 34 Office edges, and 26 archive and compression edges. The 005C baseline had 46 inputs and 529 direct edges. The 005B baseline had 38 input formats and 355 direct edges. Office adds 24 editable pairs within three document families and three new PDF exports. PDF-to-PNG ZIP remains a separate edge. Image metadata removal and ordered PDF merge are standalone operations.

Every stable `source.to.destination` ID describes an implemented route. The `available` field reports whether the installed dependencies expose the required codecs. An input probe further qualifies the available choices for that file. The native `image-routes.json` reports carry the tested route IDs for both execution paths, the source revision and the architecture. Their route lists also appear in the digest-bound regression record. Independent verification refers to the review of those artifacts and the exact OCI manifests. Codec or filename aliases add zero formats or edges.

| Engine | Formats and behavior |
|---|---|
| `images.pillow` | Sixteen canonical image formats. Single-frame output is the default. Four routes also accept explicit sequence preservation. |
| media.ffmpeg | MP3, WAV, FLAC, Ogg Audio, M4A, AAC, AIFF, AC-3, WMA, MP4, MKV, MOV, WebM, AVI, MPEG Program Stream, MPEG Transport Stream, 3GP, FLV, and ASF/WMV. Keeps the first applicable or selected tracks. The [media matrix](005c-media-conversion.md) lists codecs and options. |
| `office.libreoffice` | DOC, DOCX, ODT and RTF text documents. XLS, XLSX and ODS spreadsheets. PPT, PPTX and ODP presentations. Each family has direct editable conversions and all ten export PDF. The mandatory sandbox uses the installed LibreOfficeKit library, a private profile and disabled macros. [Office fidelity and security](005b-office-conversion.md) |
| `archives.python` | ZIP, TAR, TAR.GZ, TAR.BZ2, and TAR.XZ repack directly within the archive profile. GZIP, BZIP2 and XZ recompress directly within the single-stream profile. [Limits and fidelity](005d-1-archive-conversion.md) |
| `pdf.pypdf`, `pdf.poppler` | PDF pages can be merged or rasterized. Encrypted PDFs are not accepted. Rasterization loses searchable text and interactive features. |

ZIP limits are 2,048 central entries, 2 MiB of central directory, and 256 KiB per inspected XML declaration. The Office policy also bounds expanded package bytes, XML complexity and legacy binary inputs. The Office policy excludes ZIP64 packages, encrypted inputs and macro-enabled variants. General ZIP archives use the separate bounded archive profile. An 8 KiB signature sample, a 15-second default identification deadline, capped FFprobe packet-analysis settings, and the existing worker resource boundary keep intake bounded. OLE probing checks encryption markers where available; an unrecognized legacy protection variant may fail only in conversion.

The new lightweight OLE directory reader uses the pinned [olefile 0.47](https://pypi.org/project/olefile/). Media probes use limits from the [FFmpeg format options](https://www.ffmpeg.org/ffmpeg-formats.html) under the existing network-restricted worker boundary.

## Image decoder and encoder coverage

The image adapter decodes the source using its matched Pillow plugin and passes the decoded pixels directly to the output plugin. The table describes supported output and applicable input boundaries.

| Format | Decoder and encoder constraints |
|---|---|
| JPEG | JPEG decoder. Lossy 8-bit grayscale or RGB output. Composites alpha over white or a selected color. |
| PNG | PNG or APNG decoder. Output retains alpha and supported unsigned 16-bit grayscale. APNG output is available from animated WebP with sequence preservation. |
| WebP | libwebp decoder and encoder. 8-bit color with alpha. Lossy quality or lossless mode. Sequence preservation from GIF and APNG. |
| BMP | BMP decoder and encoder. Windows BMP output. Alpha is viewer-dependent. |
| GIF | GIF decoder composites frames and applies disposal. GIF output quantizes one frame to at most 256 palette colors and supports single-level transparency. |
| TIFF | Pillow TIFF decoder with libtiff codec support. Writes TIFF in supported modes, including per-page alpha and unsigned 16-bit grayscale. TIFF-to-TIFF can retain the page set or select one page. |
| HEIC/HEIF | libheif and libde265 decode supported HEIC input. x265 writes one lossy 8-bit HEVC image, with alpha where present, in a HEIC container. Direct conversion and metadata removal share a 16-million-pixel limit and an 8,192-pixel side limit. Known out-of-range inputs omit the HEIC choice. |
| AVIF | Pillow libavif decoder and encoder. Writes one lossy 8-bit image with optional alpha. Frame selection is available for animated input. |
| ICO | Extracts the largest representation available to Pillow. Writes a transparent square and supported standard sizes from 16 through 256 pixels. |
| TGA | Reads true-color 24/32-bit uncompressed or RLE TGA. Writes uncompressed true-color TGA with optional alpha. |
| JPEG 2000 | OpenJPEG decodes boxed JP2 and raw codestream input. Writes boxed lossless 8-bit RGB/RGBA JP2. |
| PCX | PCX decoder. Encodes 8-bit-per-channel RGB after compositing alpha. |
| PBM | Reads text/binary PBM. Writes binary 1-bit monochrome with dithering. |
| PGM | Reads text/binary PGM. Writes binary 8-bit grayscale. PNG output can preserve supported high-precision unsigned source samples. |
| PPM | Reads text/binary PPM. Writes binary 8-bit-per-channel RGB after compositing alpha. |
| QOI | QOI decoder and encoder. Lossless 8-bit RGB/RGBA output. |

The four sequence choices are GIF to WebP, APNG to WebP, WebP to APNG, and TIFF to TIFF. APNG uses the PNG format ID and a `.png` result. The TIFF-to-TIFF edge is included in the 555 total and serves both page extraction and preservation. See [image fidelity and qualification](005a-2-image-compatibility.md) for resource limits, variant exclusions, and release evidence.
