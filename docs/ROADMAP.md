# Roadmap

## Milestone 001 · Security, stability, and release qualification

Stabilize the existing engines and conversion pages. Qualify current dependency fixes, validate upload and job cleanup, restore Office conversion, verify format behavior, and require both Linux architectures to qualify before any release. Keep platform-specific results and open gaps in the qualification evidence. Keep draft PR #1 open for owner review.

## Milestone 002 · Catalog preparation and reproducible operations

Complete install, update, and rollback qualification against an owner-approved immutable release on a disposable NAS environment. Validate storage ownership, clean uninstall, private access, and appropriate defaults for lower-memory systems. Prepare the TrueNAS Community Apps contribution alongside the existing Docker and Dockge paths.

### TrueNAS Community Apps submission path

Reviewed 2026-12-04 against the official contribution guide. Recheck the catalog rules and rendering library before starting the upstream work. [TrueNAS Apps contribution guide](https://github.com/truenas/apps/blob/master/CONTRIBUTIONS.md)

1. Qualify and obtain owner approval for a versioned, publicly pullable image. Record its manifest digest, supported architectures, resource defaults, data ownership, release notes, and rollback instructions.
2. Check existing catalog issues and PRs for duplicate work. After owner approval to engage upstream, coordinate through the catalog issue tracker and open a draft contribution against the Community train.
3. Prepare a small definition under `ix-dev/community/convert-a-tron/` using a comparable single-container app and the current non-v1 rendering library. Supply `app.yaml`, `ix_values.yaml`, `questions.yaml`, `README.md`, `templates/docker-compose.yaml`, and `templates/test_values/basic-values.yaml`. Keep generated catalog output out of the submission.
4. Define the UI port, the writable job volume and scratch limits, the app portal and health check, and the existing UID/GID 568 security settings. Use standard container resources within the assigned boundaries. Keep host management APIs and shared management sockets out of the design. Document a versioned image reference and explicit ownership for any operator-selected storage.
5. Render with the catalog's `.github/scripts/ci.py` and the `--render-only=true` option. Run its full test flows against disposable resources after approval. Inspect rendered security settings and test startup, conversion, retention, upgrades, and rollback. Generate metadata with the catalog's metadata script and follow its guidance for generated fields.
6. Complete the catalog app-addition checklist with links to the upstream source, license, docs, images, and test evidence. Coordinate icon and screenshot CDN upload with the reviewer. Submission and acceptance are separate from a local Custom App install.

Upstream coordination and submission are pending owner approval. Meeting the technical requirements is one part of the catalog review.

## Milestone 003 · Universal identification and adapters

Introduce content-based intake, a directed capability registry, isolated adapter execution and a single-upload UI while preserving the dedicated pages and previously qualified direct pairs. See [capabilities](CAPABILITIES.md), [API](API.md) and [resource qualification](RESOURCE-LIMITS.md).

## Milestone 004A · Storage, worker boundaries and deployment qualification

Use independently bounded upload admission, staged storage and worker scheduling. Enforce mandatory per-job Landlock in the Linux image and retain bounded tmpfs alongside dedicated disk-backed scratch. The app still uses in-process single-use leases. See [deployment qualification](DEPLOYMENT.md) for appliance and Dockge procedures; actual management UI tests require an authorized disposable host and accessible immutable candidates. Do not touch production or submit upstream until approved.

## Milestone 004B · Asynchronous queues and batch conversion

Design restart-safe authorized job records, fair scheduling, bounded batch fan-out, progress and cancellation on top of the storage and sandbox primitives. Reuse existing direct edges rather than introducing automatic chaining. Evaluate descendant reaping across service failure and fault recovery on the deployment target before making long-running jobs persistent. The [queue architecture decision record](004b-queue-architecture.md) is the proposed design checkpoint, with [API and scheduling](004b-queue-api-and-limits.md) and [implementation and qualification](004b-queue-qualification.md).

004B-3 adds supervised single-workspace identification, direct conversion and retained downloads. 004B-4 adds the [batch API and browser workflow](004b-4-batch-workflow.md). The [004B-5 readiness matrix](004b-5-final-qualification.md) records the evidence and outstanding deployment and release decisions. [Development handoff](HANDOFF.md) · [004B-3 checkpoint](004b-3-background-execution.md)

## Milestone 005 · Major conversion format expansion

- Expand the verified images, audio, video, Office documents, and PDF matrix incrementally. Then evaluate e-books, archives, 3D models, structured data, fonts, and geospatial formats based on clear use cases.
- Review each new engine's dependencies, licensing, network and filesystem access, supported platforms, limits, and failure modes. Require representative benign fixtures and regression tests before promoting a capability to verified.
- Add explicit multi-step conversion planning and fidelity warnings, asynchronous jobs with progress and cancellation, batch processing, opt-in hardware acceleration, stronger worker isolation, and authorized storage-to-storage conversions in separately reviewed milestones.

See [Architecture](ARCHITECTURE.md) for the design boundaries and capability state definitions.

005A established the expanded image baseline with nine PNG-centered additions. 005A-2 expands direct capabilities, adds HEIC still output, bounds a small set of sequence-preserving operations and introduces per-file batch options. [005A scope and evidence](005a-advanced-images.md) · [005A-2 fidelity and evidence](005a-2-image-compatibility.md)

005B adds editable Office conversion within text, spreadsheet and presentation families and qualifies their PDF exports. [Office coverage and release review](005b-office-conversion.md)

005C expands the native FFmpeg container matrix, lossless audio precision, video encoder choices and bounded track selection. A follow-up can qualify stream copy for specifically selected codec and container pairs, including packet integrity and time-base handling. [Media matrix and qualification](005c-media-conversion.md)

005D-1 adds bounded ZIP and TAR repacking and single-stream compression conversion. [Archive limits and fidelity](005d-1-archive-conversion.md)

005D-2 defines explicit JSON, YAML, XML and tabular data mapping contracts, including schema and parser bounds.
