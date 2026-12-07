# Milestone 005D-1 archive conversion

## Routes and settings

| Profile | Canonical format IDs | Direct routes |
|---|---|---:|
| Multi-member archives | ZIP (`zip`), TAR (`tar`), TAR.GZ (`tgz`), TAR.BZ2 (`tbz2`), TAR.XZ (`txz`) | 20 |
| Single compressed streams | GZIP (`gz`), BZIP2 (`bz2`), XZ (`xz`) | 6 |

Each pair of distinct formats within a profile has a direct route. Compound and short TAR extensions share one ID, and downloads use compound suffixes. Stream routes preserve the bytes inside one compression stream. Archive routes preserve regular file bytes, relative paths, and explicit directories, including empty directories. Routes across the two profiles, raw extraction, recursive unpacking, and multi-input archive creation are outside this milestone. Nested archives are opaque member data.

ZIP accepts Store and Deflate, with Deflate at level 6 by default. GZIP and BZIP2 accept levels 1–9, and XZ accepts levels 1–6. Their default is 6. Uncompressed TAR and stored ZIP members have no level setting. The capabilities API supplies typed destination settings. Dedicated pages, universal intake, and the retained queue use the same validation. Batch jobs retain accepted settings through reload and one authorized retry.

The implementation uses CPython `zipfile`, `tarfile`, `zlib`, `gzip`, `bz2`, and `lzma`. There are no additional runtime dependencies. Py7zr was evaluated for 7Z. Its writer factory redirects extracted bytes, while header loading, solid decompression, filter chains, and its additional codec dependencies would need their own bounds, inventory, and native qualification. 7Z remains outside coverage. [Py7zr API](https://py7zr.readthedocs.io/en/latest/api.html) · [Py7zr changelog](https://py7zr.readthedocs.io/en/latest/Changelog.html)

## Member and storage policy

ZIP identification first applies the existing OOXML and OpenDocument policies. Recognized Office declarations and reserved package markers remain on that path when malformed, unsupported, or encrypted. A TAR with reserved paths or declarations that would make its ZIP result appear to be an Office package is rejected for that output. TAR identification checks a USTAR or GNU USTAR header and checksum, or the two zero blocks of an empty TAR. For compressed input the probe checks up to 1 KiB of decoded prefix and reads up to 2 MiB of compressed input. Full integrity validation takes place during conversion. Filename extensions and upload MIME types do not choose the parser.

- Only regular files and directories are permitted. Member names use forward slashes with nonempty portable components. Absolute paths, traversal, drive and device names, ambiguous separators, controls, and trailing spaces or dots are rejected. Paths must be unique, including equivalent Unicode and case-insensitive spellings, and files cannot occupy a directory's path.
- ZIP accepts a single contiguous, non-ZIP64 archive with bounded central and local headers and consistent entry sizes, offsets and optional data descriptors. Encryption, unsupported methods, alternative path metadata, overlapping or trailing data, and special types are rejected.
- TAR accepts regular files and directories in USTAR/GNU headers and local PAX paths and timestamps. Links, devices, FIFOs, sparse entries, global PAX, extended attributes, and other extension records are rejected. TAR requires aligned zero padding and two termination blocks. Compressed input must terminate as one stream. GZIP and BZIP2 checksums and the XZ check are required. Concatenated streams and trailing bytes are rejected.
- ZIP comments and selected timestamp and ownership extras are discarded. Outputs use 0644 files and 0755 directories. ZIP dates are 1980-01-01 00:00:00. TAR uses Unix epoch timestamps and numeric owner/group 0. Original ownership, timestamp, permission, ACL, privileged-bit, and extended-attribute fidelity is outside the profile.

| Bound | Value |
|---|---|
| Members | 2,048 |
| Names | 1,024 UTF-8 bytes, 255 bytes per component, at most 32 components |
| Metadata | 2 MiB ZIP central directory, 4 MiB aggregate ZIP local headers or TAR metadata, 4 KiB per ZIP extra field/PAX body and per GZIP header |
| Expanded bytes | 128 MiB per member, 256 MiB aggregate or per standalone stream |
| Compression pressure | Expanded bytes limited to 2,048 × stored bytes plus 8 MiB, subject to the absolute limits |
| XZ decoder memory | 64 MiB |
| Worker and disk | Existing address-space, timeout, file-size, scratch, and retained-storage limits |

Member names are passed to archive writers as format fields. Workers stream content in bounded chunks without creating member paths on disk. Landlock and seccomp are required for archive routes. Retained workers have read-only access to their canonical input and writable access to their one workspace. The existing supervisors enforce deadlines and positive reaping. The worker closes and reopens the result, fully decodes its members, and compares paths, types, per-member lengths and SHA-256 digests, aggregate length, directory entries, and normalized metadata. ZIP CRCs, compression checks, and archive termination must pass before a download or retained result can be published.

## Native qualification and release review

The existing native workflow inventories the exact Python and compression packages and records every legacy HTTP and retained route against the same revision. The archive fixtures cover Unicode names, explicit directory and empty entries, different compression characteristics, invalid names and types, truncation, encryption, declared expansion and real streamed expansion limits. The retained suite adds a 16 MiB workload, constrained scratch, cancel and timeout with reaping, and the queue suite verifies retry and owner-scoped download. The draft PR records exact native run and OCI digests.

- The 005C AMD64 and ARM64 SBOMs both report Python `3.14.4-1ubuntu0.2`, zlib `1:1.3.dfsg+really1.3.1-1ubuntu3.2`, libbz2 `1.0.8-6ubuntu0.1` and liblzma `5.8.3-1ubuntu0.1`. The recorded distro builds include Canonical's fixes for CVE-2026-27171 and CVE-2026-85091 in zlib, the cited bzip2 and XZ notices, and the September Python update. The repacker uses header parsing and bounded decoding and excludes the TAR extraction-filter path. Compare the 005D-1 package inventory, exact-image scan, independent bundled-native scan, and Python audit against current advisories before release. [zlib CVE-2026-27171](https://ubuntu.com/security/CVE-2026-27171) · [zlib CVE-2026-85091](https://ubuntu.com/security/CVE-2026-85091) · [bzip2 update](https://ubuntu.com/security/notices/USN-8685-1) · [XZ update](https://ubuntu.com/security/notices/USN-8945-1) · [Python update](https://ubuntu.com/security/notices/USN-8744-1) · [TAR filter advisory](https://ubuntu.com/security/CVE-2026-82049)
- CPython upstream fixed ZIP decompression allocation CVE-2026-15310 and TAR extraction-filter CVE-2026-19672 in 3.14.8. Canonical still lists both for Ubuntu 26.04 as needing evaluation. ZIP identification rejects BZIP2, LZMA and Zstandard methods before opening any entry, including Office declarations. TAR repacking parses headers and streams payloads without invoking extraction filters. These paths avoid the affected operations. The Ubuntu packages remain tracked separately. [Python security release](https://www.python.org/downloads/release/python-3148/) · [ZIP advisory](https://ubuntu.com/security/CVE-2026-15310) · [TAR advisory](https://ubuntu.com/security/CVE-2026-19672)
- Both baseline SBOMs list Poppler `26.01.0-2ubuntu0.3`. CVE-2026-131846 affects Splash rendering and the PDF rasterization route invokes `pdftoppm`. Track it as potentially applicable while Canonical evaluates Ubuntu 26.04. CVE-2026-131847 affects NSS signature verification. The runtime includes NSS and Ubuntu 26.04's fix is deferred. Convert-A-Tron exposes PDF rasterization and merge, with no signature-verification operation. Reachability of the affected NSS calls through those supported operations is unconfirmed. The December upstream release notes do not establish a fix in the installed package. Both findings stay open pending patch or exact-build applicability evidence. [Splash advisory](https://ubuntu.com/security/CVE-2026-131846) · [NSS advisory](https://ubuntu.com/security/CVE-2026-131847) · [Poppler releases](https://poppler.freedesktop.org/releases/)
- FFmpeg CVE-2026-137076, Poppler CVE-2026-93653, LibreOffice CVE-2026-126796 and CVE-2026-87932, and the exact-binary HEVC corresponding-source, notice and patent licensing review remain tracked. The HIGH/CRITICAL release gate still applies. [005C release review](005c-media-conversion.md) · [Container release process](RELEASE.md)
