# Release qualification

Use draft PR #1 for Milestone 001 qualification. Reviewers should verify the signed-off source commit, both architecture manifests, the matching scan and SBOMs, and the operator-facing smoke results.

## Candidate workflow

The qualification workflow builds an OCI archive once per native Linux architecture. It loads that archive for runtime tests and scans the OCI layout from the same archive. The build records the source revision in the OCI image configuration. The workflow refreshes Trivy's database, records the database metadata, audits the Python dependency resolution, enumerates installed Python versions, and saves a CycloneDX SBOM per architecture.

The Docker rollback test runs the Dockge Compose definition with a temporary volume and networking disabled. It verifies health and image identity across the previous public image, the candidate, and the previous image again. It also checks that the temporary volume survives both transitions. The previous image only receives a health request and a benign volume marker.

The gate requires both jobs to succeed and requires an Ubuntu and Python scan result for each candidate config digest. HIGH and CRITICAL findings block release, including findings with no available fix. Tests, evidence generation, and artifact identity checks also fail closed. GitHub Actions saves scan, build, package, and test evidence as `qualification-amd64` and `qualification-arm64`; installable candidate archives are retained only after a successful gate. Review the report at the revision that was actually scanned.

PR, scheduled, and main-branch push events qualify only. An approved GHCR publication requires a manual run on `main` from the repository owner, an explicit publish selection and version, and success on both architectures. Configure a required reviewer on the `ghcr-release` GitHub environment where the repository plan supports it. Keep release credentials and environment settings under owner control. Publication re-verifies the two artifact fingerprints and transfers their existing manifests as one OCI index using digest preservation. The optional `latest` update requires its own explicit selection.

## Operator validation and rollback

1. Record the current image index digest, Compose values, and relevant NAS storage configuration. Wait for active jobs to finish.
2. Use a disposable Docker or TrueNAS test environment and unused port. Point the stack to an owner-approved index digest. Verify the health indicator and run representative conversions with benign files.
3. Reapply the previous digest and values to verify rollback. Reuse only storage layouts whose compatibility was reviewed. Keep a backup of operator-managed configuration instead of relying on a floating tag.
4. Record the old and new digest, architecture, installed settings, and test results. Obtain owner authorization separately before application of the change on a production host.

Catalog inclusion and publication are separate approval steps. See the [TrueNAS submission roadmap](ROADMAP.md#truenas-community-apps-submission-path).
