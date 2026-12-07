# Architecture

Convert-A-Tron aims to be a universal, privacy-focused conversion platform for self-hosters. Its practical goal is to recognize as many formats as possible and offer technically compatible outputs with predictable fidelity, resource use, and isolation. TrueNAS Community Apps, standard Docker, and Dockge are first-class distribution targets.

## Milestone 001 boundaries

The current app is a FastAPI service with one page per input format and dedicated PDF and metadata tools. `app/formats.py` defines canonical source formats, aliases, and allowed direct outputs. The pages, API capabilities, and backend validation read that same registry. The conversion worker dispatches to Pillow and pillow-heif, pypdf, Poppler, LibreOffice, or FFmpeg. It reports failure through a bounded exit status and the API supplies sanitized errors.

The API admits a limited number of upload requests. It counts multipart bytes before spooling, validates the declared format and requested output, and stages into a private job directory with generated filenames. Blocking conversions run in subprocesses. A job lock spans staging, conversion, and response streaming. Request teardown owns normal deletion. A periodic sweep removes expired unlocked jobs after abnormal termination.

Image decoders compare detected content with the declared format. PDF operations parse PDF structure. FFmpeg selects an allowed demuxer from the registry entry, and Office delegates document recognition to its import filters. Universal content identification remains planned. Filename aliases and MIME headers are useful hints, and the engine still validates the input.

## Trust boundaries

The container runs as UID/GID 568 with a read-only root, no Linux capabilities, no-new-privileges, and private writable scratch storage. On Linux, conversion workers inherit a seccomp rule that denies creating non-Unix sockets, use of io_uring, and process-group escape through common syscalls. The HTTP service keeps its normal listener. The worker also applies CPU, address-space, and file-size limits. LibreOffice starts in its own job-local profile and worker environment.

Workers still share the container's filesystem, UID, kernel, and local IPC scope. A job directory is an ownership and cleanup mechanism. Treat it as separate from a security sandbox. The current isolation reduces direct worker egress and resource exposure but cannot guarantee containment of a compromised native parser. Keep the Docker socket, unrelated host paths, and credentials outside the container. Favor a dedicated worker boundary with restricted filesystem access for stronger isolation.

## Design for later milestones

- **Adapters and registry.** Keep engine flags and behavior inside adapters. An adapter should declare its inputs, outputs, prerequisites, probe methods, limits, and output checks. Use canonical identifiers for formats and keep extensions, MIME types, and container/codec information as separate properties. Probe a small bounded sample in an isolated worker and represent ambiguous or conflicting results explicitly.
- **Conversion planning.** Model each supported operation as a directed edge with fidelity, speed, and resource characteristics. A future planner can offer reviewed multi-step paths and show loss before execution, including metadata, animation, layers, formulas, fonts, embedded objects, coordinate reference systems, and precision.
- **Job execution.** Keep admission, storage lifetime, worker execution, and response handling separable. Future queued jobs can add state, progress, cancellation, retries, and batch fan-out under storage and concurrency budgets. Keep enough state for recovery and let operators choose retention.
- **Hardware and limits.** Keep CPU-only operation as the portable default. Treat GPU access and hardware codecs as opt-in capabilities with device and driver checks, resource accounting, and an explicit fallback policy. Expose validated limits for workers, memory, CPU time, disk, uploads, output size, and retention.
- **Storage authorization.** A future storage adapter should use administrator-provisioned roots and per-job source and destination authorization. Start with read-only inputs, write to temporary names in the destination, check output, and finalize atomically where the filesystem supports it. Make collision and overwrite policy explicit. Resolve paths safely across traversal, symbolic links, and races. Keep NAS management APIs and unrestricted host access outside this feature.

## Capability vocabulary

| State | Meaning |
|---|---|
| Implemented | A route and adapter exist and normal validation can accept the operation. |
| Verified | A benign fixture and output checks passed for a specific candidate, platform, and environment, with evidence. |
| Experimental | Explicitly opt-in, with known limitations and reduced support expectations. |
| Planned | A design goal without an available conversion. |

These states apply to individual capabilities. A supported file extension alone says little about all possible tracks, profiles, or embedded objects.
