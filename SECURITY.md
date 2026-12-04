# Security policy

Convert-A-Tron is designed for trusted private networks. Keep direct public exposure disabled. For remote access, use an authenticated TLS reverse proxy or a private overlay network with access controls, request limits, and rate limits.

Report a suspected vulnerability privately using GitHub's security reporting feature when available. Include the affected app commit or image digest, architecture, and a concise account of what happened. Avoid posting private uploads, credentials, or sensitive diagnostics in public issues. [Private vulnerability reporting](https://github.com/endless1233214/Convert-A-Tron/security/advisories/new)

See [Architecture](docs/ARCHITECTURE.md) for worker and filesystem trust boundaries and [Release qualification](docs/RELEASE.md) for the scanner gate.

Use only the tested Linux runtime with a mandatory Landlock filesystem policy, inherited worker limits and seccomp network restrictions. No Docker socket, credentials or unrelated filesystems should be mounted into Convert-A-Tron. The API and workers still share the kernel and UID; keep privileged control of the container separate. Removing a job does not securely erase filesystem blocks or copies in backups, swap or snapshots. [Scratch storage and data privacy](docs/RESOURCE-LIMITS.md)
