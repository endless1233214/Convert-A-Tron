# Release qualification

Use the Security Maintenance 001 draft for review of the legacy release candidate. Verify the source commit, both platform manifests and configs, the matching scans and SBOMs, and the operator-facing smoke results. [Security assessment](SECURITY-MAINTENANCE-001.md)

## Candidate workflow

The qualification workflow builds an OCI archive once per native Linux architecture. It loads that archive for runtime tests and scans the OCI layout from the same archive. The build records the source revision in the OCI image configuration. The workflow refreshes Trivy's database, records the database metadata, audits the exact installed Python pins through PyPA and OSV, and runs a separate Grype scan against the bundled libraries identified from the image.

The registry rehearsal uses a disposable registry and verifies the digest, pulls the exact platform image, and runs the candidate smoke checks. Both rehearsal and release assembly revalidate the independent native scan and the checksums of the separate qualification reports. Review both rehearsal records before authorizing publication.

The gate requires both jobs to succeed and requires an Ubuntu and Python scan result for each candidate config digest. HIGH and CRITICAL findings block release, including findings with no available fix. Tests, evidence generation, and artifact identity checks also fail closed. GitHub Actions saves scan, build, package, and test evidence as `qualification-amd64` and `qualification-arm64`; installable candidate archives are retained only after a successful gate. Review the report at the revision that was actually scanned.

PRs, scheduled runs, and main-branch pushes qualify only. The draft holds publication pending parser remediation and distribution review. A future approved GHCR publication requires an owner-initiated manual run on `main`, an explicit publish selection and version, and success on both architectures. The release job uses the owner-controlled `ghcr-release` GitHub environment. Publication re-verifies the two artifact fingerprints and transfers the exact manifests as one OCI index. The optional `latest` update requires its own explicit selection.

## Operator validation and rollback

1. Record the current image index digest, Compose values, and relevant NAS storage configuration. Wait for active jobs to finish.
2. Use a disposable Docker or TrueNAS test environment and unused port. Point the stack to an owner-approved index digest. Verify the health indicator and run representative conversions with benign files.
3. Rehearse rollback only to a previously approved, security-fixed digest with a reviewed compatible storage layout. If no such digest is available, suspend access or keep the affected routes offline while awaiting a corrected image. Keep a backup of operator-managed configuration and record the immutable digest.
4. Record the old and new digest, architecture, installed settings, and test results. Obtain owner authorization separately before application of the change on a production host.

Catalog inclusion and publication are separate approval steps. See the [TrueNAS submission roadmap](ROADMAP.md#truenas-community-apps-submission-path).
