# Security policy

For the opt-in queue, dedicate a trusted HTTPS hostname and configure exact trusted proxy addresses. Keep the upstream reachable only by that proxy. Queue and legacy execution run in separate instances. Queue owner cookies scope private uploads and retained results, and deployments still require the private-network or authenticated boundary below. [Queue trust and recovery](docs/004b-3-background-execution.md)

Convert-A-Tron is designed for trusted private networks. Keep direct public exposure disabled. For remote access, use an authenticated TLS reverse proxy or a private overlay network with access controls, request limits, and rate limits.

Report a suspected vulnerability privately using GitHub's security reporting feature when available. Include the affected app commit or image digest, architecture, and a concise account of what happened. Avoid posting private uploads, credentials, or sensitive diagnostics in public issues. [Private vulnerability reporting](https://github.com/endless1233214/Convert-A-Tron/security/advisories/new)

See [Architecture](docs/ARCHITECTURE.md) for worker and filesystem trust boundaries and [Release qualification](docs/RELEASE.md) for the scanner gate.

Use only the tested Linux runtime with a mandatory Landlock filesystem policy, inherited worker limits and seccomp network restrictions. No Docker socket, credentials or unrelated filesystems should be mounted into Convert-A-Tron. The API and workers still share the kernel and UID; keep privileged control of the container separate. Removing a job does not securely erase filesystem blocks or copies in backups, swap or snapshots. [Scratch storage and data privacy](docs/RESOURCE-LIMITS.md)

005A uses a signed upstream FFmpeg 8.1.4 build for both executables. Native qualification checks the actual shared libraries and absence of distro fallback packages. Poppler CVE-2026-93653 remains reachable in PDF rasterization. The 004B-5 findings and fresh 005A scan require review before production sign-off. Additional image decoders run within the same bounded workers. [FFmpeg prerequisite](docs/005a-ffmpeg.md) · [Baseline parser findings](docs/004b-5-final-qualification.md#reachable-parser-findings)
