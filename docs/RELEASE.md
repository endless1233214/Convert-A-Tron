# Release qualification

Review the signed-off source commit, both architecture manifests, matching scans and SBOMs, and operator-facing smoke results. The [004B-5 readiness matrix](004b-5-final-qualification.md) tracks the queue candidate. Draft PR #1 retains Milestone 001 evidence.

## Candidate workflow

The qualification workflow builds an OCI archive once per native Linux architecture. It loads that archive for runtime tests and scans the OCI layout from the same archive. The build records the source revision in the OCI image configuration. The workflow refreshes Trivy's database, records the database metadata, audits the Python dependency resolution, enumerates installed Python versions, and saves a CycloneDX SBOM per architecture.

Milestone 003 qualification adds identification of every supported input, the 123 direct conversions, media-track requirements and single-use staging. Inspect each architecture's `resource.json` for sustained conversion, scratch exhaustion, expiration, memory, CPU and health results. The digest-bound regression report also records that benchmark. See [resource limits](RESOURCE-LIMITS.md). TrueNAS rendering and hardened Compose smoke results are not appliance lifecycle qualification.

Milestone 004A adds production sandbox canaries and `disk-scratch.json` from a host-provisioned, bounded ext4 filesystem to each candidate's regression evidence. The milestone draft additionally runs the exact qualified amd64 archive through a longer endurance and a space-conditional large upload test. Review those separate artifacts, including skips, and distinguish results for upload and staging from actual conversion. [Disposable deployment qualification](DEPLOYMENT.md)

The Docker rollback test runs the Dockge Compose definition with a temporary volume and networking disabled. It verifies health and image identity across the previous public image, the candidate, and the previous image again. It also checks that the temporary volume survives both transitions. The previous image only receives a health request and a benign volume marker.

The gate requires both jobs to succeed and requires an Ubuntu and Python scan result for each candidate config digest plus an independent scan of bundled native components. HIGH and CRITICAL findings block release, including findings with no available fix. Tests, evidence generation, and artifact identity checks also fail closed. GitHub Actions saves scan, build, package, and test evidence as `qualification-amd64` and `qualification-arm64`; installable candidate archives are retained only after a successful gate. Review the report at the revision that was actually scanned.

PR, scheduled, and main-branch push events qualify and rehearse only. A forthcoming queue release needs successful native AMD64 and ARM64 qualification and endurance, the AMD64 multi-gigabyte workload, and both isolated registry rehearsals. An approved GHCR publication requires a manual run on the **final `main` revision** from the repository owner and an explicit publish selection and version. A qualification-only dispatch can select `qualify_queue` and leave `publish` off. Configure a required reviewer on the `ghcr-release` GitHub environment where the repository plan supports it. Keep release credentials and environment settings under owner control. The final revision must produce its own qualification and digests.

## Proposed release notes and version

`v0.4.0` is the proposed first minor version for the opt-in queue. Choose and approve the immutable tag after the final source revision and candidate index are known.

- Added a dedicated HTTPS batch interface with content-based identification, explicit direct-conversion selections, progress, cancellation, one authorized retry after interruption, and retained downloads.
- Preserved the lightweight converter and all 123 direct conversion pairs. Queue deployments retain one active workspace and require worker isolation.
- Cancellation and deletion remain available when mutation receipt quotas are saturated, provided SQLite can commit the release. A retry of an upload with an uncertain acknowledgement preserves its original key for the same selection in the open page.
- Durable starts require independent capped ext4 filesystems and operator-mediated dirty recovery. The profile and lifecycle instructions describe deployment prerequisites and the storage and appliance configurations awaiting qualification.

Install and roll back with the [profile and lifecycle procedures](DEPLOYMENT.md). Preserve a consistent offline copy of compatible metadata and retained files when rollback requires it.

The publication job re-verifies candidate hashes and compares the evidence to separately retained, immutable artifacts from the same run. It transfers the existing manifests as one OCI index without rebuilding. Both the version and commit tags are checked before any write and immediately before each copy. An identical digest is a no-op. Any different digest on either immutable tag stops release. A lookup that fails due to authentication, connectivity, or other unexpected conditions also stops release. The optional `latest` update requires a separate owner selection and follows the immutable tags.

Keep GHCR write access limited to the serialized owner-approved workflow. The OCI Distribution API does not provide a portable atomic create-only tag operation. An out-of-band writer racing the final write is outside this guarantee. After a network interruption, rerun the **same publish job** so it uses the same qualified artifacts. It checks tags and skips matching digests. If those artifacts have expired, qualify again and choose a fresh version if the resulting digest differs from a tag already written.

Each architecture rehearses against a disposable loopback registry. The test interrupts an active blob upload, retries, checks both registry manifests and the index by digest, verifies an identical retry and a conflicting tag, then pulls and runs the local platform by manifest digest. The CI run also retains the official TrueNAS renderer and disposable Compose test results for the staging package. [TrueNAS package](../packaging/truenas/README.md)

## Operator validation and rollback

1. Record the current image index digest, Compose values, and relevant NAS storage configuration. Wait for active jobs to finish.
2. Use a disposable Docker or TrueNAS test environment and unused port. Point the stack to an owner-approved index digest. Verify the health indicator and run representative conversions with benign files.
3. Reapply the previous digest and values to verify rollback. Reuse only storage layouts whose compatibility was reviewed. Keep a backup of operator-managed configuration instead of relying on a floating tag.
4. Record the old and new digest, architecture, installed settings, and test results. Obtain owner authorization separately before application of the change on a production host.

Catalog inclusion and publication are separate approval steps. See the [TrueNAS submission roadmap](ROADMAP.md#truenas-community-apps-submission-path).
