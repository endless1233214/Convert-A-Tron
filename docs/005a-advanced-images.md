# Milestone 005A advanced image conversion

The development base is [draft PR #11](https://github.com/endless1233214/Convert-A-Tron/pull/11) at `91378fd0bb10949ea93aebc900a4bad591eddc61`. All nine ZIP sizes and SHA-256 hashes in the owner NAS directory `Convert-A-Tron-artifacts/m004b5-47528443418` matched its verification record. The offline OCI index matched `sha256:6ab0e498c20ca1e549cf92906919ad689e81c31d296063586916feb66f91b49c`. [004B-5 native qualification](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47528443418)

## Scope and evidence

The baseline has 7 image formats, 26 recognized input formats including PDF, and 123 general direct edges. This candidate has 16 image formats, 35 recognized input formats, and 141 general direct edges. The separate PDF-to-PNG ZIP edge and the existing standalone operations retain their own counts. Every addition connects one format to PNG in both directions. Other combinations require a user-selected intermediate conversion.

The native workflow records actual codec inventories for both architectures, verifies both FFmpeg executables, tests every direct route through the legacy HTTP and retained workers, and validates the decoded outputs. It also exercises the queue, recovery and storage controls, browser engines, dependency audit, image scans, SBOM, immutable registry rehearsal and the AMD64 TrueNAS renderer. The AMD64 qualification repeats the multi-gigabyte media test because this milestone changes the FFmpeg runtime. Evidence is revision-specific. The draft PR records the exact run and resulting digests when available.

## Fidelity and limits

Each conversion writes one frame or page. Frame/page selection is zero-based, and the supported animation and multipage inputs include GIF, WebP, AVIF and TIFF. Animation and page sets are not emitted by the converter. PNG and selected advanced routes preserve alpha where their outputs can represent it. JPEG, PCX and Netpbm flatten alpha onto white unless a background is specified. GIF quantizes to a 256-color palette with single-level transparency.

EXIF orientation is applied before encoding. PNG retains supported 16-bit unsigned grayscale data. AVIF, QOI, TGA, PCX, Netpbm and advanced JPEG 2000 output are deliberately limited to the modes in the capability matrix. Compatible ICC profiles are passed through for JPEG, PNG, WebP, TIFF and AVIF. When a CMYK source has a valid compatible profile, RGB conversion uses Little CMS. Other metadata can be dropped, and the strip option removes the profile and embedded metadata while retaining alpha the target supports.

Image geometry is bounded by the configured pixel limit and a 32,768-pixel side limit. Each image has at most 64 selectable frames/pages. An ICO directory can contain up to 64 entries. Output is padded to a transparent square and contains the applicable standard sizes from 16 to 256 pixels. ICO input extracts its largest representation as selected by Pillow. Decoded output is validated inside the worker before publication.

## Release boundaries

The native CI jobs run the existing release checks. Full appliance lifecycle and native ZFS quota enforcement still require separately approved disposable hosts. Production release, package visibility, catalog submission and versioned publication remain gated. See the [FFmpeg prerequisite](005a-ffmpeg.md) and [security policy](../SECURITY.md) for unresolved parser findings.

For the next image milestone, qualify HEIC encoding in both worker modes with bounded resources and validate animation preservation for a small set of sequence-to-sequence routes. Align conversion options with the decoder and encoder behavior for each route before widening coverage.
