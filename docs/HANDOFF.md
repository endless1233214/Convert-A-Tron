# Convert-A-Tron development handoff

## 005D-1 archive conversion

005D-1 starts from exact [draft PR #15](https://github.com/endless1233214/Convert-A-Tron/pull/15) head `33b12f7f74e22271f2704978243101305c446ec9`. All seven ZIPs from [run 47690071900](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47690071900) matched GitHub's sizes and SHA-256 hashes in the owner NAS directory `Convert-A-Tron-artifacts/m005c-47690071900`. The offline assembly from both candidates and both independent reports reproduced `sha256:8fd8130b61454e1fb9dbe5fc23bfa4e522b9254c98fb864d88f2271b9406802e`. Both registry rehearsals matched the rebuilt index and their platform digests.

The archive candidate adds eight canonical inputs and 26 direct routes, for 54 inputs and 555 routes. [Stacked draft PR #16](https://github.com/endless1233214/Convert-A-Tron/pull/16) records the exact candidate revision, native qualification, OCI digests and open release findings. [Capability matrix](CAPABILITIES.md) · [Archive security, limits and fidelity](005d-1-archive-conversion.md)

Independent ChatGPT and owner review precede release. The next checkpoint is 005D-2 structured data conversion, including explicit JSON, YAML, XML and tabular mapping contracts.

## 005C history

005C starts from exact [draft PR #14](https://github.com/endless1233214/Convert-A-Tron/pull/14) head 8c4a8b49ab9477b709e4fb7f7828ac370baac953. All seven ZIPs from [run 47677495071](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47677495071) matched their GitHub sizes and hashes on the owner NAS in Convert-A-Tron-artifacts/m005b-47677495071. An offline rebuild from both candidates and independent reports matched sha256:bf0060f360488e3c301b2c9c5ea31ed044e58183805014600be6019e92a10576.

The candidate brings the registry to 46 recognized inputs and 529 direct routes, up from 38 and 355. It adds typed media settings, track selection and output-profile checks. [Stacked draft PR #15](https://github.com/endless1233214/Convert-A-Tron/pull/15) records the exact source, native evidence and immutable candidate digests as they become available. [Capability matrix](CAPABILITIES.md) · [Media fidelity, inventory and release blockers](005c-media-conversion.md)

Independent ChatGPT and owner review accepted 005C as the development baseline.

## 005B history

005B starts from exact [draft PR #13](https://github.com/endless1233214/Convert-A-Tron/pull/13) head d8d1f3770efbcdec556c716de5d445f2f71b11de. All seven ZIPs from [run 47575597234](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47575597234) matched their GitHub sizes and hashes on the owner NAS in Convert-A-Tron-artifacts/m005a2-47575597234. The offline OCI build reproduced sha256:a47f81c800fddb03664f8e95d62b705d486614aaa3d8b379e0f21186fe2a720b. The archive's VERIFICATION.md binds candidate and independent reports to the checks.

The candidate adds 24 editable text, spreadsheet and presentation routes and three PDF exports, for 38 recognized inputs and 355 general direct edges. HEIC metadata removal now uses the same encoder limits as direct conversion. Draft PR #14 records exact source, native evidence, candidate digests and remaining release blockers. [Stacked draft](https://github.com/endless1233214/Convert-A-Tron/pull/14) · [Capability matrix](CAPABILITIES.md) · [Office fidelity, policy, and qualification](005b-office-conversion.md) · [005A-2 evidence](005a-2-image-compatibility.md)

## 004B-5 history

Milestone 004B-5 completes the review corrections and exercises the opt-in batch workflow under sustained load, large transfers and recovery. See the [release-readiness matrix](004b-5-final-qualification.md), [deployment profiles and lifecycle procedure](DEPLOYMENT.md), [batch workflow](004b-4-batch-workflow.md), [queue design](004b-queue-architecture.md), [storage and HTTPS setup](004b-2-durable-intake.md), and [supervised execution and recovery](004b-3-background-execution.md).

The 004B-5 stack starts at exact qualified [draft PR #10](https://github.com/endless1233214/Convert-A-Tron/pull/10) head `50db9cbc0b5d805a540280915d01468acffc2377`. The owner NAS preserves all six ZIPs from [run 47521082197](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47521082197) in `Convert-A-Tron-artifacts/m004b4-47521082197`. Its `VERIFICATION.md` binds the ZIPs and independent reports to their manifests and the offline reproduction `sha256:f9d4bbe97db19269bc2f7ba497504b6ec7aa58496fc7aedd87e47981ad1cf405`. Earlier evidence stays in its original NAS directories. The stacked PR description holds the 004B-5 source revision, CI run and image digests when available.

For local Linux qualification, build an isolated image and pass its tag to `scripts/test_supervision.py`, `scripts/test_queue_store.sh` in both storage modes, `scripts/test_queue_https.py` and `python -m scripts.qualify_queue`. The browser suite uses Playwright Chromium, Firefox and WebKit and provisions capped tmpfs mounts. The large and endurance scenarios provision independent capped ext4 filesystems. See the [native workflow](../.github/workflows/publish-container.yml) for the complete gates.

Independent ChatGPT and owner review precede further release action. The next product-development milestone is 005, major conversion format expansion. [Qualification plan](004b-queue-qualification.md)
