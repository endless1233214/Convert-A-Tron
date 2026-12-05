# Milestone 005A-2 image compatibility and sequence preservation

The candidate stacks on [draft PR #12](https://github.com/endless1233214/Convert-A-Tron/pull/12) at `eea7d593041202ea08d3e1ea069ae89d94798f98`. All seven ZIPs from [run 47552027215](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47552027215) matched the lengths and digests in the owner NAS archive `Convert-A-Tron-artifacts/m005a-47552027215`. Offline reconstruction compared both native reports, verified manifests, configs and layers, and reproduced `sha256:74b2d981fc85901981d000f19224b0ae5041161d3f5c359d134078971692209b`.

## Image fidelity

The input catalog stays at 16 canonical image formats and 35 recognized inputs including PDF. Image edges increase from 54 to 241. The full general graph increases from 141 to 328, plus the separate PDF-to-PNG ZIP edge. For a given input, use the advertised capability, the detected characteristics, and the route-specific warning. [Capability matrix](CAPABILITIES.md)

JPEG, WebP, AVIF, HEIC and GIF can change color values. GIF can reduce a source to a 256-color palette and single-level transparency. BMP alpha varies by reader. JPEG, PCX and Netpbm composite onto white unless a background color is supplied. Unsigned 16-bit grayscale is retained in supported PNG and TIFF outputs and scaled to 8-bit when reduced to an 8-bit output. ICO selects the largest input representation and resizes and pads output to fit standard sizes. EXIF orientation is applied to pixels. Compatible ICC profiles can be preserved for JPEG, PNG, WebP, TIFF, AVIF and HEIC. A compatible CMYK profile is used to convert to sRGB when the output needs it. The metadata removal option also removes compatible ICC profiles.

### HEIC encoding

The output is an 8-bit 4:2:0 HEVC still image with the `heic` major brand and MIME type `image/heic`. Quality accepts 1 through 100 and defaults to 80. The encoder uses a single x265 frame thread without a worker pool and accepts at most 16 million pixels and an 8,192-pixel side. The worker decodes the result, checks its dimensions, bit depth and item count, and confirms the emitted container brand. The encoder can retain an alpha auxiliary image and compatible ICC profile. Source EXIF and XMP are dropped after orientation is applied. The file can carry standard color signaling needed for display.

Tests use representative fixtures that round-trip through libheif and libde265. Output support covers ordinary HEIC stills. Higher bit depth, HDR gain maps, depth, Live Photos, bursts, auxiliary item sets and Apple device or OS compatibility remain outside qualification. ICC retention and straight alpha are tested on a representative oriented sample.

The Python wrapper source is BSD-3-Clause. The wheel's bundled license notice describes GPLv2 distribution due to x265 and gives the libheif/libde265 source references and license terms. Before distribution, the owner needs to resolve corresponding-source and notice obligations for the exact binaries and HEVC patent licensing for the intended distribution. Qualification of an isolated candidate does not resolve those obligations. [Wheel's bundled licenses](https://github.com/bigcat88/pillow_heif/blob/v1.9.0/LICENSES_bundled.txt) · [HEVC patent licensing program](https://www.via-la.com/licensing-programs/hevc-vvc/)

### Sequences and pages

| Source → output | Preservation behavior |
|---|---|
| GIF → WebP | Encodes the decoded canvas after applying GIF composition and disposal. GIF repeats are converted to total plays, with unlimited looping preserved. |
| APNG → WebP | Encodes the decoded canvas after applying PNG blend and disposal. Inputs with a separate default poster can use frame extraction. |
| Animated WebP → APNG | Writes decoded canvases as APNG, retaining order, durations, loop count and alpha. |
| TIFF → TIFF | Writes pages in order, retaining each page's geometry, supported pixel mode and compatible ICC profile. It writes fresh TIFF tags. |

Preserved animations require whole-millisecond delays of 1 through 65,535 and at most 65,535 plays, with 0 for infinite looping. Changing frame count, timing, geometry, loop count or alpha during encoding fails validation. The encoder may coalesce equivalent adjacent frames, in which case preservation fails. WebP-to-GIF remains single-frame because palette reduction, loop translation and centisecond timing need their own preservation contract. Animated AVIF still supports frame selection. Animated AVIF output remains outside the preservation set.

The source limit is 64 frames or pages, with 80 million cumulative decoded pixels for multi-image inputs and the existing per-frame pixel limit and 32,768-pixel side limit. Preservation retains at most 64 MiB of prepared frame pixels, budgeted conservatively at four bytes per pixel. Decoder and encoder temporary allocations remain subject to the worker memory limit. The existing output, scratch, isolation, timeout and cancellation controls also apply. The default is frame or page zero, and explicit extraction and preservation are mutually exclusive.

## Qualification and release boundaries

The native AMD64 and ARM64 jobs test each registered edge through the legacy HTTP and retained-worker paths. They also exercise the four sequence options, single-frame defaults, malformed input and resource rejection, image integrity, durable scheduling and browser recovery. Compare `image-routes.json`, the codec inventory, the app and wheel audits, and the regression report against the exact revision in the stacked draft. Candidate child manifest and index digests are recorded in the draft and its native registry rehearsal. [Release qualification](RELEASE.md)

The native assessment found HIGH and CRITICAL matches for the prior custom FFmpeg 8.1.4 build using a separate component SBOM. This candidate upgrades to signed FFmpeg 9.1. It also updates pillow-heif to 1.9.0 for libheif 1.23.7, whose upstream release fixes HIGH findings in the baseline's 1.23.6. Native qualification checks the runtime versions before creating the SBOM. The separate CPE scan and the exact-image Ubuntu/Python scan both feed the HIGH/CRITICAL release gate. CPE matches and the upstream advisories require review for actual reachability and release applicability. [FFmpeg download](https://ffmpeg.org/download.html) · [FFmpeg advisories](https://ffmpeg.org/security.html) · [libheif security release](https://github.com/strukturag/libheif/releases/tag/v1.23.7)

Canonical still defers a fix for Poppler CVE-2026-93653 on Ubuntu 26.04. Upstream Poppler 26.12.0 reports general malformed-document fixes without confirming remediation for this CVE. Keep the existing isolated PDF renderer for development qualification. Hold public release pending confirmed remediation or an owner-reviewed restricted release policy on an authenticated private network. [Ubuntu CVE status](https://ubuntu.com/security/CVE-2026-93653) · [Poppler releases](https://poppler.freedesktop.org/)
