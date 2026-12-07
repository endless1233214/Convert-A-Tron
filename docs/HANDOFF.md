# Security Maintenance 001 handoff

Security Maintenance 001B is the restricted maintenance follow-up. Read its [scope, worker policy, and release blockers](SECURITY-MAINTENANCE-001B.md) before considering publication. The full development security draft preserves the archive and PDF matrix for separate review.

The maintenance branch targets main at `0235816eda9ad3862c73c75514dc6e6fe4305889`. Its focused backport reuses PR #1 and applicable later parser, filesystem, storage, and worker hardening. Main's Trivy schedule is preserved.

Qualified 005C and 005D-1 remain separate development baselines. Their source revisions are `33b12f7f74e22271f2704978243101305c446ec9` and `49219f9074c635d08fae28c698c11ccd33adcc87`. The NAS holds the original 005C evidence and the historical and maintenance inventories under the project's artifact directory. See the [security assessment](SECURITY-MAINTENANCE-001.md) for public image identities, remediation status, and the development follow-up.

The draft PR records the exact maintenance revision, test results, image digests and outstanding release blockers. Independent ChatGPT and owner review precede publication and production changes.
