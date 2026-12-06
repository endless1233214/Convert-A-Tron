# Milestone 005C media conversion

38 recognized inputs and 355 direct routes in 005B become 46 inputs and 529 direct routes. Media contributes 254 routes, including Ogg-to-Ogg and M4A-to-M4A for codec changes. The 241 image and 34 Office routes retain their place in the registry. The four image sequence modes, PDF rendering, ordered PDF merge and image metadata removal continue separately.

## Audio outputs

| Canonical format | Default output | Additional output codec |
|---|---|---|
| MP3 | MP3 | |
| WAV | PCM little-endian | |
| FLAC | FLAC | |
| Ogg Audio | Vorbis | Opus |
| M4A | AAC | ALAC |
| AAC | AAC in ADTS | |
| AIFF | PCM big-endian | |
| AC-3 | AC-3 | |
| WMA | WMAv2 in ASF | |

Ogg Audio is one routing identity. The .oga and .opus extensions are input filename hints. Select Opus explicitly when encoding Ogg. M4A is the audio-only ISO MP4 profile and ALAC is an encoder choice. WMA is the audio-only ASF profile and ASF/WMV is its video counterpart. The engine accepts AIFF and AIFF-C by content under the same identity. Audio-only inputs can use any audio target in the table. Audio extraction from a video container requires an applicable audio track.

WAV and AIFF support 16, 24 and 32 integer bits. The qualified FLAC and ALAC profiles support 16 and 24. FFmpeg's experimental 32-bit FLAC encoding remains outside the matrix. In the default integer path, a recognized input depth rounds up to a supported depth or is rejected if the destination cannot represent it. WAV and AIFF preserve supported 32- or 64-bit floating-point PCM. FLAC and ALAC require an explicitly selected integer depth for floating-point PCM. An explicit depth, rate or channel setting can change decoded samples. The native matrix independently compares decoded 24- and 32-bit PCM for the qualified lossless settings. Bitrate is a target. The MP3 and Vorbis quality controls use their encoder-specific scales.

## Video outputs

| Canonical format | Default video | Other video codecs | Audio when present |
|---|---|---|---|
| MP4 | H.264 | AV1 | AAC |
| MKV | H.264 | VP9, AV1 | AAC |
| MOV | H.264 | | AAC |
| WebM | VP9 | AV1 | Opus |
| AVI | MPEG-4 Part 2 | | MP3 |
| MPEG Program Stream | MPEG-2 | | MP2 |
| MPEG Transport Stream | H.264 | | AAC |
| 3GP | H.264 | | AAC |
| FLV | H.264 | | AAC |
| ASF / WMV | WMV2 | | WMAv2 |

Video routes require a regular video track. Content identification can also recognize a supported video container that has only audio. Attached pictures are excluded from video indexes. Defaults select the first regular video and the first audio track. Settings use zero-based ordinals within each track type, while the UI labels tracks starting from one.

The output uses 8-bit limited-range 4:2:0. Recognized PQ, HLG and Dolby Vision streams are rejected. Rotation in 90-degree increments is applied to pixels. Odd dimensions are padded by one pixel where needed. The resolution presets produce an even canvas and either fit the display aspect ratio with padding or stretch to fill it. With no preset the coded dimensions drive the output. MPEG Program Stream and ASF default to 25 fps. AVI uses constant-frame-rate encoding. The other profiles use variable-frame-rate encoding when no frame rate is selected, subject to container time-base rounding. Selecting a frame rate can drop or duplicate frames. Hardware acceleration, HDR and professional mastering are outside qualification.

Every route transcodes the selected streams. Source metadata, subtitles, cover images, chapters and attachments are discarded. Container-generated metadata and codec headers can be present. Stream copying is deferred to a separately qualified set of pairs with packet and timestamp checks. Engine inventory entries for raw codecs, codecs with only a decoder, mux-only forms, experimental profiles, and HEVC output do not add direct routes.

## Qualification and security

The native AMD64 and ARM64 workflows attach media-inventory.json to each qualification artifact. It records the signed 9.1 build, demuxer and muxer lists, decoder and encoder lists, global pixel and sample formats, and encoder, decoder and container-specific capabilities. The dual-path matrix compares actual output streams and the 005C draft tracks the corresponding run and exact OCI manifest digests. The opt-in large-queue gate repeats the multi-gigabyte FLAC-to-WAV transfer on AMD64. The existing native release workflow retains its final endurance scenarios and release gates.

AIFF/AIFC, raw AC-3, ASF, MPEG Program Stream, MPEG Transport Stream, 3GP and FLV add container entry points and their downstream decoders. Review the exact image and native-component scan results for the signed upstream build and its APT dependencies. The existing independent native scan, image scan, Python audit and HIGH/CRITICAL release gate remain mandatory. FFmpeg CVE-2026-137076 remains open for the shipped release. The per-operation process lifecycle reduces cross-owner exposure through decoder context reuse. [FFmpeg advisory index](https://ffmpeg.org/security.html) · [Debian FFmpeg record](https://security-tracker.debian.org/tracker/CVE-2026-137076)

3GP shares the MOV/ISO BMFF parser already reached by the baseline. MPEG PS and TS can route embedded MPEG video, MP2, AAC or AC-3 streams through their decoders. ASF can route Windows Media audio and video streams, FLV can route H.264 and AAC, and AIFF can route PCM. These are representative decoder paths. The signed runtime inventory is broader than the tested profiles. Canonical lists libaom 3.13.1-2ubuntu0.1 as its Ubuntu 26.04 fix for CVE-2026-56208. The exact native image scans establish which library builds and advisories apply to each candidate. [FFmpeg muxer and demuxer documentation](https://ffmpeg.org/ffmpeg-formats.html) · [Ubuntu AOM notice](https://ubuntu.com/security/notices/USN-8772-1)

Poppler CVE-2026-93653 and LibreOffice CVE-2026-126796 and CVE-2026-87932 remain tracked. HEVC and its bundled dependencies still require exact-binary corresponding-source, notice and patent licensing review. Existing Office structural and output validation stays in force. See the [Office security review](005b-office-conversion.md) and [Poppler advisory](https://ubuntu.com/security/CVE-2026-93653).
