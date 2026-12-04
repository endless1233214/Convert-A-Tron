# Architecture

Convert-A-Tron aims to be a universal, privacy-focused conversion platform for self-hosters. Its practical goal is to recognize as many formats as possible and offer technically compatible outputs with predictable fidelity, resource use, and isolation. TrueNAS Community Apps, standard Docker, and Dockge are first-class distribution targets.

## Milestone 003 pipeline

The FastAPI service keeps dedicated converter pages and adds a universal upload flow. The format declarations in `app/formats.py` feed the directed registry in `app/registry.py`. The registry describes engines, formats, direct edges, track prerequisites, fidelity and availability; the UI, API and worker use those declarations. Worker-only adapters implement images, media, Office and PDF operations independently.

The API reserves admission before parsing multipart content, counts it before spooling, and stages into a private job directory with generated filenames. The initial filename and MIME cannot dispatch a parser. An isolated worker reads an 8 KiB signature prefix and uses only a compatible bounded probe. Validated results are used to choose one direct edge; the worker rechecks source and result. A mismatch warning accompanies successful conversion where applicable. There is no automatic chaining.

For the universal flow the browser submits bytes once. When compatible outputs exist, a short-lived lease takes over the same admission slot and file lock. An independent owner cookie and one-use bearer token authorize converting or cancelling the retained job. Claiming atomically returns ownership to request teardown, which cleans after response streaming or disconnect. Expiry and graceful shutdown clean unclaimed leases. A process restart invalidates all tokens; the existing unlocked job sweeper catches directories left by abnormal termination. Run one API process per scratch store with this in-memory lease implementation. [API details](API.md)

The identification worker distinguishes RIFF, EBML, ISO media, raw/tagged audio, raster and HEIF signatures, PDF, and Office ZIP/OLE types. Media probes report actual codec/track presence, ignoring attached cover art for video eligibility. ZIP package identification reads capped directory and declaration metadata without extracting it. OLE distinguishes specific document streams and recognized encryption markers; some legacy encryption may only be caught when LibreOffice rejects the file. Unknown, unsupported, ambiguous, malformed, encrypted and unavailable outcomes are explicit. No client MIME is trusted.

## Trust boundaries

The container runs as UID/GID 568 with a read-only root, no Linux capabilities, no-new-privileges, and private writable scratch storage. On Linux, conversion workers inherit a seccomp rule that denies creating non-Unix sockets, use of io_uring, and process-group escape through common syscalls. The HTTP service keeps its normal listener. The worker also applies CPU, address-space, and file-size limits. LibreOffice starts in its own job-local profile and worker environment.

Workers still share the container's filesystem, UID, kernel, and local IPC scope. A job directory is an ownership and cleanup mechanism. Treat it as separate from a security sandbox. The current isolation reduces direct worker egress and resource exposure but cannot guarantee containment of a compromised native parser. Keep the Docker socket, unrelated host paths, and credentials outside the container. Favor a dedicated worker boundary with restricted filesystem access for stronger isolation.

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
