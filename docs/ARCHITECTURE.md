# Architecture

Convert-A-Tron aims to be a universal, privacy-focused conversion platform for self-hosters. Its practical goal is to recognize as many formats as possible and offer technically compatible outputs with predictable fidelity, resource use, and isolation. TrueNAS Community Apps, standard Docker, and Dockge are first-class distribution targets.

## Milestone 003 pipeline

The FastAPI service keeps dedicated converter pages and adds a universal upload flow. The format declarations in `app/formats.py` feed the directed registry in `app/registry.py`. The registry describes engines, formats, direct edges, track prerequisites, fidelity and availability; the UI, API and worker use those declarations. Worker-only adapters implement images, media, Office and PDF operations independently.

The API reserves admission before parsing multipart content, counts it before spooling, and stages into a private job directory with generated filenames. The initial filename and MIME cannot dispatch a parser. An isolated worker reads an 8 KiB signature prefix and uses only a compatible bounded probe. Validated results are used to choose one direct edge; the worker rechecks source and result. A mismatch warning accompanies successful conversion where applicable. There is no automatic chaining.

For the universal flow the browser submits bytes once. Worker admission is independent of upload requests, retained input count/bytes, and disk reservations. Each lease gets its own independently named HTTP-only cookie and bearer token. Two first-time responses cannot overwrite each other's cookie. A worker slot and adequate workspace are checked before consuming a one-use token. Claiming atomically returns job and disk ownership to request teardown; cleanup runs after the descriptor-backed stream or client disconnect. Expiry and graceful shutdown clean unclaimed files. An exclusive mount lock permits immediate removal of unlocked orphan job directories after process restart in managed scratch modes. There is still one API process per scratch store and no persistent queue. [API details](API.md)

The identification worker distinguishes RIFF, EBML, ISO media, raw/tagged audio, raster and HEIF signatures, PDF, and Office OOXML, ODF, RTF and OLE types. Media probes report actual codec/track presence, ignoring attached cover art for video eligibility. ZIP package identification checks capped directory and declaration metadata, then streams bounded XML checks without extracting the archive. OLE inspection distinguishes specific document streams and recognizable encryption markers. LibreOffice can reject unsupported legacy protection during import. Unknown, unsupported, ambiguous, malformed, encrypted and unavailable outcomes are explicit. No client MIME is trusted.

## Trust boundaries

The container runs as UID/GID 568 with a read-only root, no Linux capabilities, no-new-privileges, and private writable scratch. The worker applies address-space, CPU and file limits, and seccomp blocks non-Unix sockets, io_uring and process-group escape through common syscalls. Mandatory Linux mode then installs a Landlock ABI 3+ filesystem allowlist before importing format parsers. It allows the current job for read/write (not execution), selected read-only libraries, executable/runtime directories, fonts and narrow system files. It grants no access to the job root, peers, or general /proc. ABI 6+ adds kernel restrictions on external abstract Unix sockets and signals. Unsupported or blocked Landlock makes the worker fail closed. The Linux Office adapter uses the installed LibreOfficeKit API with a job-local profile and macros disabled.

The shared kernel, UID and namespace still matter. Landlock does not hide every filesystem metadata operation or mediate all IPC on older ABIs; public runtime roots must not contain credentials or added mounts. The HTTP service marks itself non-dumpable in the production Linux image, keeps credentials out of the worker environment, and passes only the authorized job lock plus redirected standard streams. Parent-death signalling covers the actual worker; an unprivileged init reaps orphaned descendants. Rely on whole-container supervision to terminate descendants that survive a hard service crash. The service rejects unsafe worker-result file types, links, owners, lengths, unexpected metadata fields and wrong output signatures, then streams a pinned file descriptor. It is not a content-safety certification for downloaded bytes. Keep the Docker socket, credentials and unrelated host paths outside this container. [Linux Landlock reference](https://docs.kernel.org/userspace-api/landlock.html)

## Opt-in background execution

The 004B queue uses a separate HTTPS instance and one hard-capped workspace. A serialized SQLite actor claims work before launch, while a runner performs input verification, waiting, hashing and file copying outside the async request loop. It alternates identification and conversion when both stages are eligible, and rotates among owners with FIFO ordering within each stage. The foreground launcher and private container lifetime fence protect cleanup and recovery. [Execution and recovery](004b-3-background-execution.md)

## Image formats and option binding

Advanced image descriptors define canonical names, MIME hints and Pillow codecs. The direct registry lists explicit pairs and exposes the same data to the dedicated pages, universal identification, API and batch queue. Header checks precede the selected Pillow parser. The image worker validates geometry, frame bounds and decoded output before the HTTP or queue publication path can access it.

Execution settings are typed JSON values bound to the selected edge. Legacy clients and jobs with default settings retain their original behavior. Jobs with explicit options store a versioned policy in the same transaction as the edge and output, and retries reuse that stored policy. The scheduler, worker and publication path validate the saved policy before acting. A rollback to an older image cannot execute jobs using the newer settings policy.

## Design for later milestones

- **Adapter growth.** Add engines through the graph and isolate them individually before widening input support. See the [capability registry](CAPABILITIES.md) for the current boundaries.
- **Conversion planning.** Model each supported operation as a directed edge with fidelity, speed, and resource characteristics. A future planner can offer reviewed multi-step paths and show loss before execution, including metadata, animation, layers, formulas, fonts, embedded objects, coordinate reference systems, and precision.
- **Job execution.** Keep admission, storage lifetime, worker execution, and response handling separable. Future queued jobs can add state, progress, cancellation, retries, and batch fan-out under storage and concurrency budgets. Keep enough state for recovery and let operators choose retention.
- **Hardware and limits.** Keep CPU-only operation as the portable default. Treat GPU access and hardware codecs as opt-in capabilities with device and driver checks, resource accounting, and an explicit fallback policy. [Scratch storage and resource qualification](RESOURCE-LIMITS.md) distinguishes bounded tmpfs from disk-backed operator quotas.
- **Storage authorization.** A future storage adapter should use administrator-provisioned roots and per-job source and destination authorization. Start with read-only inputs, write to temporary names in the destination, check output, and finalize atomically where the filesystem supports it. Make collision and overwrite policy explicit. Resolve paths safely across traversal, symbolic links, and races. Keep NAS management APIs and unrestricted host access outside this feature.

## Capability vocabulary

| State | Meaning |
|---|---|
| Implemented | A route and adapter exist and normal validation can accept the operation. |
| Verified | A benign fixture and output checks passed for a specific candidate, platform, and environment, with evidence. |
| Experimental | Explicitly opt-in, with known limitations and reduced support expectations. |
| Planned | A design goal without an available conversion. |

These states apply to individual capabilities. A supported file extension alone says little about all possible tracks, profiles, or embedded objects.
