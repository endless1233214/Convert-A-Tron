# Security Maintenance 001

Assessment date December 7, 2026. The maintenance draft targets main at `0235816eda9ad3862c73c75514dc6e6fe4305889`. It carries forward PR #1 at `bd6825a675653ac24e54a579a4895d0031ac179b`. Main's Michigan 7 AM Trivy schedule is preserved. [PR #1](https://github.com/endless1233214/Convert-A-Tron/pull/1) · [Main's failed security run](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47694825823)

## Public distribution

These tags resolved without authentication to the following index bytes. The publication-run completion date is used below. The archived registry record includes resolved AMD64 and ARM64 manifest and config digests, full revision labels, and config timestamps.

| Tags | Published | OCI index |
|---|---|---|
| `latest`, `sha-0235816` | 2026-11-10 | `sha256:2fdf8bc22f2d8763a7bb754945de44c3389f47ef7f6609cfb6207469e1ebcb54` |
| `sha-d864b1b` | 2026-08-06 | `sha256:d3fefd09554f9caa2df82ab46edd9489b5cbedf96767cffecc64aa8cf50281fd` |
| `sha-de3897a` | 2026-08-06 | `sha256:7b99191a6b3628098ec2ccc6cf4f88c0a2023bcb1eaa0e11a7121b7c8f5963dd` |
| `sha-196a143` | 2026-08-06 | `sha256:87e2d1ccbf3b175071a01ee21727057413bf06658ff81cb733bbd17ca7faa2a1` |
| `sha-f954887` | 2026-08-06 | `sha256:0c33f270d0216a4c93d3ca06535fa4a3a0d5c25d245b7d1b88a3f8f00e632138` |
| `sha-750df67` | 2026-08-06 | `sha256:a7ff846ea4d53e5c2d833774f7525d82922f72514165a24a08578a56fc14b045` |

The November index points to AMD64 `sha256:8fef80c654f8bed11b100f1b2dc0fa5d377c16a6fa1df17f12e1e85659911560` and ARM64 `sha256:ffb6e92e06baa4ee0b18a61038c8a3fc243be57faef23adfbee9e34ea9f11eb4`. Both build logs record Pillow 11.3.0, multipart 0.0.20, pypdf 5.9.0, FastAPI 0.116.1, Starlette 0.47.3, Uvicorn 0.35.0 and pillow-heif 1.5.0. Consult the archived stopped-image inventories for exact historical packages, ELF objects and distribution version labels. The November workflow is the authority for the publication event. [November publication](https://github.com/endless1233214/Convert-A-Tron/actions/runs/42923298681)

## Python exposure and remediation

| Advisory | Affected range and first fixed version | Application reach |
|---|---|---|
| Pillow CVE-2026-112396 | 11.3.0 to before 13.0.0. Fixed in 13.0.0. | TIFF encoding is offered. |
| Pillow CVE-2026-112902 and CVE-2026-112404 | Through 12.3.0 and 8.1.0 to before 13.0.0 respectively. Both fixed in 13.0.0. | TIFF decoding and encoding and image metadata handling are offered. |
| python-multipart CVE-2026-24486 | Before 0.0.22. | Requires non-default filename-preserving disk upload settings. Installed-version exposure alone does not establish that configuration. |
| python-multipart CVE-2026-42561 and CVE-2026-53539 | Before 0.0.27 and 0.0.30 respectively. | Multipart parsing is an upload entry point. |
| Starlette CVE-2025-62727 | 0.39.0 through 0.49.0. Fixed in 0.49.1. | Previously shipped static files and download responses use Starlette's file-serving path. |
| Starlette CVE-2026-54283 | 0.4.1 to before 1.3.1. | The affected framework is installed in the November image. Review the advisory's specific path separately. |

The candidate preserves the exact 25-package 005C lock on both architectures, including Pillow 13.0.0, multipart 0.0.32, pypdf 7.2.0, FastAPI 0.162.0, Starlette 1.10.0, Uvicorn 0.54.0, pillow-heif 1.9.0 and olefile 0.47. The build runs pip check before removing pip. CI compares the final installed inventory to the lock and audits those exact installed pins against PyPA and OSV without dependency resolution. An exact-version GitHub Advisory Database, PyPA, and OSV query is archived on the NAS. A zero-match audit is a database observation at the time of the query. [Pillow release](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html) · [Multipart filename advisory](https://github.com/advisories/GHSA-wp53-j4wj-2cfg) · [Multipart header advisory](https://github.com/advisories/GHSA-pp6c-gr5w-3c5g) · [Multipart resource advisory](https://github.com/advisories/GHSA-5rvq-cxj2-64vf) · [Starlette Range advisory](https://github.com/advisories/GHSA-7f5h-v6xp-fcq8) · [Starlette CVE-2026-54283](https://github.com/advisories/GHSA-82w8-qh3p-5jfq)

All 12 public platform manifests contain Pillow 11.3.0, multipart 0.0.20, Starlette 0.47.3 and pypdf 5.9.0. The published pin audit found advisory matches for those dependencies and for the runtime pip package. The affected pypdf pin is used by the standalone PDF operations. The candidate removes pip from the runtime after compatibility validation. The NAS archive includes exact-version results for all 34 distinct historical pins.

## Candidate controls and scope

The candidate retains the published converter pages and advertised direct pairs. Audio routed into a media container remains audio-only with an explicit compatible encoder. The maintenance branch keeps the legacy HTTP interface and standalone tools. It brings forward capped multipart parsing, private bounded scratch profiles, worker result descriptor pinning, mandatory Landlock and seccomp in the image, fresh per-job parser processes, worker deadlines and reaping, a private LibreOfficeKit profile, Office input policy and PDF output validation. The media worker selects a fixed demuxer and restricts protocols to file and pipe. Existing safe single-range static requests remain available; the API caps range header size and count.

The legacy path shares the supervisor, release and worker boundaries applicable to pooled synchronous conversions. The opt-in development queue has additional owner credentials, immutable retained uploads, a dedicated attempt workspace, recovery fencing and stricter legacy-IPC restrictions. The maintenance draft exposes no retained queue. These queue-specific controls remain required in the development follow-up.

The Dockerfile retains the authenticated Ubuntu 26.04 index and signed FFmpeg 9.1 source. At assessment the official 26.04 tag resolved to the same base index. The build updates installed util-linux and Perl binary packages through the signed Ubuntu repositories and checks the security notice version floors using dpkg. It also checks the OpenSSL, Expat, libxml2 and system libaom version floors. Use Debian's tracker for the published Debian artifacts and Canonical for Ubuntu package builds, with epochs and backports retained. [util-linux notice](https://ubuntu.com/security/notices/USN-9444-1) · [Perl notice](https://ubuntu.com/security/notices/USN-9471-1) · [OpenSSL notice](https://ubuntu.com/security/notices/USN-9466-1) · [Expat notice](https://ubuntu.com/security/notices/USN-9276-1) · [libxml2 notice](https://ubuntu.com/security/notices/USN-8910-1) · [libaom notice](https://ubuntu.com/security/notices/USN-8772-1)

The runtime inventory binds wheel-controlled ELF paths, hashes, loader dependencies, reported release versions and component identities to the platform image and config. It includes FreeType, libpng and the backends reported by libavif in addition to existing image codecs. The OS package inventory records separate system libraries. The independent native-component scan and exact-image HIGH/CRITICAL gate remain in place. Candidate report hashes are bound to the test evidence and OCI record.

## Production blockers

- **Poppler CVE-2026-93653.** The PDF-to-PNG route invokes `pdftoppm` and reaches the Splash renderer. Ubuntu 26.04 still defers the fix. A supervised deadline bounds an attempt. Production approval requires a vendor-patched package, an authenticated and reviewed backport, or separately approved restrictions on PDF rasterization. [Canonical advisory](https://ubuntu.com/security/CVE-2026-93653)
- **Poppler CVE-2026-131846 and CVE-2026-131847.** Treat the Splash image-rendering issue as potentially applicable. Canonical still lists the first issue for evaluation and defers the NSS fix. Standalone NSS validation runs through `pdfsig`, which the app does not invoke. Repeated signature-validation reachability through the supported application routes remains unconfirmed. The exact loader inventory records both Poppler utilities and LibreOffice's runtime libraries. [Splash advisory](https://ubuntu.com/security/CVE-2026-131846) · [NSS advisory](https://ubuntu.com/security/CVE-2026-131847) · [Upstream Poppler releases](https://poppler.freedesktop.org/releases/)
- **LibreOffice CVE-2026-126796 and CVE-2026-87932.** Upstream records 26.8.3 for embedded database registration and 26.2.7/26.8.1 for the DOCX export issue. Confirm the exact Ubuntu backport before treating the installed package as patched. The maintenance worker preflights active Office package content and exports PDF. The editable development stack exposes DOCX output and needs its own export path review. [LibreOffice advisories](https://www.libreoffice.org/security/)
- **FFmpeg CVE-2026-137076.** The signed FFmpeg 9.1 build is within upstream's affected range. Fresh conversion processes avoid reusing decoder state across jobs. Track the upstream patch independently. [Canonical advisory](https://ubuntu.com/security/CVE-2026-137076) · [FFmpeg security](https://ffmpeg.org/security.html)
- **Pillow wheel libraries.** Pillow 13.0.0 ships FreeType 2.14.3 and libpng 1.6.58 in the Linux wheels. The upstream wheel recipe and candidate runtime agree. Canonical's system FreeType patches apply to a separate binary. Track FreeType CVE-2026-50811 and CVE-2026-95512 and the patch series associated with CVE-2026-10701. libpng GHSA-qvg3-h654-xq3j affects releases through 1.6.58 and is fixed in 1.6.59. Reachability of its specific sequential-read sequence remains unconfirmed. Use verified security-fixed wheels or rebuild Pillow against verified maintained libraries, then qualify both platforms. [Pillow wheel versions](https://github.com/python-pillow/Pillow/blob/13.0.0/.github/dependencies.json) · [FreeType CVE-2026-50811](https://ubuntu.com/security/notices/USN-8562-1) · [FreeType CVE-2026-95512](https://ubuntu.com/security/notices/USN-8881-1) · [FreeType patch series](https://bugzilla.mozilla.org/show_bug.cgi?id=2038537) · [libpng advisory](https://github.com/pnggroup/libpng/security/advisories/GHSA-qvg3-h654-xq3j)
- **Distribution review.** Review corresponding source, notices, and HEVC patent obligations for the actual binary manifests on both platforms. Current workflow intentionally holds production publishing pending this review and parser remediation.

## Development follow-up

Base the follow-up on qualified archive draft PR #16 at `49219f9074c635d08fae28c698c11ccd33adcc87`. Reuse this patch's exact installed Python audit, ELF evidence, FreeType/libpng/AVIF inventory, and OS floor checks. Keep all 555 routes, the four sequence modes, standalone operations, and the native browser, storage, durable queue, recovery, and renderer gates. Evaluate a vendor-authenticated Poppler fix independently. Keep the development and maintenance reviews separate and avoid importing archive, media, Office or queue feature expansion into main through the maintenance change. [Qualified development run](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47730277754)

If shared native remediation requires changes across both branches, qualify the verified wheel and OS package changes on the 005D stack first. Port that dependency layer and the digest-bound evidence scripts to the legacy interface, then rerun both platform matrices and isolated registry rehearsals. While Poppler remediation is pending, consider a separately approved maintenance variant that disables all routes reaching the affected renderer and verifies the route policy on both platforms. Keep the full development route matrix in its separate draft.

## Owner-controlled publication and recovery

Qualification and isolated registry rehearsals run on PRs and main pushes. After the blockers are independently cleared and the owner approves release, run the owner-only protected workflow from the reviewed main revision with an explicit version. Verify the source and both certificate-bound platform images and the rebuilt multi-platform index against the recorded evidence. Transfer the verified OCI layout to immutable version and revision tags. Update latest only through its separate explicit option. Verify registry digests before deployment or announcement.

Before deploying, record the approved index, platform digest, configuration, and any compatible previously approved security-fixed index. Recover by pinning that known-good digest, preserving the configured storage, and rerunning health and benign conversion checks. While no previously distributed image has verified remediation, recovery falls back to suspending access or leaving affected conversion routes offline until a corrected image is available. Run publication and recovery only under a separate owner authorization.

## Proposed release notes and affected-version notice

**Release notes draft.** This maintenance release updates the upload and conversion dependencies and adds job isolation, bounded requests, cleanup, and verified image publication. The existing converter routes remain available, including audio-only output in compatible media containers.

**Affected-version notice draft.** The public GHCR indexes listed above contain older conversion or HTTP dependencies. Use the immutable digest to identify an installation. Owners with exposed instances should suspend public access, limit the service to trusted authenticated users, and disable unneeded upload routes at their access boundary until a reviewed replacement is available. This notice and the release notes are pending owner review.
