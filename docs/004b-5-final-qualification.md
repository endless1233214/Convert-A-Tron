# Milestone 004B-5 final qualification

The independent 004B-4 baseline is [draft PR #10](https://github.com/endless1233214/Convert-A-Tron/pull/10) at `50db9cbc0b5d805a540280915d01468acffc2377). The owner NAS archive in `Convert-A-Tron-artifacts/m004b4-47521082197` holds all six original ZIPs and their SHA-256 verification record. Offline reconstruction reproduced index `sha256:f9d4bbe97db19269bc2f7ba497504b6ec7aa58496fc7aedd87e47981ad1cf405` from independently matching reports and OCI blobs. Both registry rehearsals matched the index. [Baseline qualification](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47521082197)

## Release-readiness matrix

| Area | Evidence and readiness |
|---|---|
| 004B-4 baseline | Qualified on both native architectures at the exact baseline commit. NAS archive and offline OCI index verified. |
| 004B-5 code | The draft requires exact-revision native regressions, storage and supervision tests, browser runs, audits, image scans, SBOMs and registry rehearsal. Follow the draft PR for the exact CI run and candidate manifests. |
| Capped Linux ext4 and tmpfs | The existing independent storage and supervision tests remain gates. Rehearse lifecycle separately on each proposed deployment host. |
| Large files and endurance | The native workflow runs separate large AMD64 conversion and both architecture 30-minute endurance jobs against digest-verified candidates. Inspect the workload artifacts for measured bytes, hashes, resource use, recovery and cleanup. |
| TrueNAS staged lightweight renderer | Existing renderer coverage remains in the staged legacy profile. Appliance lifecycle and the production catalog remain gated on separate approval and evidence. |
| Queue deployment profiles | Three Compose definitions and an HTTPS deployment procedure are available. Actual management UI lifecycle and TrueNAS native ZFS enforcement require independently qualified disposable appliances. |
| Actual Safari, batch ZIP and automatic dirty-epoch recovery | Deferred. Playwright WebKit is browser-engine automation. Automatic recovery remains disabled. |
| Production and catalog | Require independent and owner review, applicable appliance lifecycle and storage evidence, a qualified final main revision, approved versioned publication, stable catalog references, and explicit upstream authorization. |

## Receipts and browser verification

Release actions use the same owner authorization and SQLite transaction as before. If receipt limits or control admission headroom are exhausted, an authorized cancellation or deletion can commit without an additional receipt. An actual SQLite page-limit error rolls back the mutation and retries the release without inserting a receipt. Existing receipt scopes, replay and disagreement checks remain in effect. Active result pins keep their original lifetimes. Regression coverage exercises concurrent release calls across per-owner and global receipt saturation, an injected SQLite page ceiling, and data or control filesystem pressure.

The browser can reconcile a lost intake response by looking up the existing operation and repeating the original key for the same selected files if needed. A second tab shares authorized history and can observe state changed by the first. Conditional polling backs off when idle, hidden or unavailable and refreshes when the tab returns. An expired credential is removed by the server during session listing or enrollment. The Playwright suite covers these paths in the three available engines.

## Reproduce the workload and crash checks

On native Linux with Docker, Python development dependencies, cgroup v2, and permission to mount disposable loopback filesystems, run `python -m scripts.qualify_queue IMAGE endurance` and `python -m scripts.qualify_queue IMAGE large`. Endurance runs at least 1,800 seconds. The large fixture uses synthetic stereo PCM in FLAC, caps control/data/workspace at 96 MiB, 16 GiB and 8 GiB, caps upload/output at 2,190/2,200 MiB, and gives the container a 3 GiB memory limit. It streams through the disposable TLS proxy, checks the stored and streamed SHA-256 and decoded PCM, and exercises a dropped download, a restart and an active cancellation.

The guest fixture in `tests/queue_vm_fixture.py` runs inside the candidate image on four bounded ext4 mounts, with the fourth mount holding only the disposable test marker. Use separate fresh roots per crash case. Cut power from the hypervisor on `VM POWER CUT READY` and confirm the old guest and container have stopped. Reboot, mount the same roots, and run the recovery side. It verifies the hot rollback journal, tests rejection without the explicit operator approval, checks committed objects and accounting over repeated startup, and exercises exactly one retry. The two windows are immediately after destination-directory synchronization and immediately after worker launch.

## Reachable parser findings

| Component | Exposure and fix status at review |
|---|---|
| FFmpeg 8.0.1 Ubuntu packages | Fixed demuxer selection and mandatory worker isolation constrain inputs. Supported media containers can still carry affected decoder inputs, including HEVC and AVI codecs. Ubuntu classifies CVE-2026-8461 as Medium priority and reports it open on 26.04. Its CVSS base score is 8.8 and FFmpeg lists an upstream 8.0.3 fix. Treat the lack of a qualified distro build or reviewed backport as unresolved before production approval. [Ubuntu tracker](https://ubuntu.com/security/CVE-2026-8461) · [FFmpeg security fixes](https://ffmpeg.org/security.html) |
| Poppler 26.01 Ubuntu packages | PDF rasterization invokes `pdftoppm` in a resource-bounded worker. CVE-2026-93653 applies to that rendering backend. Ubuntu defers the fix for 26.04. Upstream 26.12.0 also includes malformed-document fixes, whose applicability to individual findings requires vendor confirmation. [Ubuntu tracker](https://ubuntu.com/security/CVE-2026-93653) · [Poppler releases](https://poppler.freedesktop.org/) |
| JPEG libraries | JPEG input and output are supported. CVE-2018-10126 concerns a particular IJG-derived JPEG encoder path, reported in a TIFF conversion context. Ubuntu marks its libjpeg-turbo fix deferred and the distribution's TIFF package unaffected. The system-library finding alone does not establish reachability through Pillow's packaged JPEG library. [Ubuntu tracker](https://ubuntu.com/security/CVE-2018-10126) |

The HIGH/CRITICAL release gate remains in force for the exact scanned image. Record independent judgment on reachable findings with a higher CVSS rating than the distro or scanner priority before production approval. Retain private-network and worker isolation requirements while updates are pending.
