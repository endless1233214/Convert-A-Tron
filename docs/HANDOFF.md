# Convert-A-Tron development handoff

005A-2 stacks directly on [draft PR #12](https://github.com/endless1233214/Convert-A-Tron/pull/12) at `eea7d593041202ea08d3e1ea069ae89d94798f98`. Its seven-artifact NAS archive passed size and hash verification. The offline index reproduced `sha256:74b2d981fc85901981d000f19224b0ae5041161d3f5c359d134078971692209b`. [005A baseline qualification](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47552027215)

The current candidate expands general direct routes from 141 to 328 across the same 35 recognized inputs, adds HEIC output and four explicit sequence-preserving modes, and exposes accepted per-file image settings in the durable batch interface. The stacked draft records the immutable candidate revision, native results, image digests and remaining release blockers. [Capability matrix](CAPABILITIES.md) · [Image fidelity, security and qualification](005a-2-image-compatibility.md) · [005A history](005a-advanced-images.md)

Independent ChatGPT and owner review precede any release action. The next major milestone is 005B, Office and editable document conversion.

## 004B-5 history

Milestone 004B-5 completes the review corrections and exercises the opt-in batch workflow under sustained load, large transfers and recovery. See the [release-readiness matrix](004b-5-final-qualification.md), [deployment profiles and lifecycle procedure](DEPLOYMENT.md), [batch workflow](004b-4-batch-workflow.md), [queue design](004b-queue-architecture.md), [storage and HTTPS setup](004b-2-durable-intake.md), and [supervised execution and recovery](004b-3-background-execution.md).

The 004B-5 stack starts at exact qualified [draft PR #10](https://github.com/endless1233214/Convert-A-Tron/pull/10) head `50db9cbc0b5d805a540280915d01468acffc2377`. The owner NAS preserves all six ZIPs from [run 47521082197](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47521082197) in `Convert-A-Tron-artifacts/m004b4-47521082197`. Its `VERIFICATION.md` binds the ZIPs and independent reports to their manifests and the offline reproduction `sha256:f9d4bbe97db19269bc2f7ba497504b6ec7aa58496fc7aedd87e47981ad1cf405`. Earlier evidence stays in its original NAS directories. The stacked PR description holds the 004B-5 source revision, CI run and image digests when available.

For local Linux qualification, build an isolated image and pass its tag to `scripts/test_supervision.py`, `scripts/test_queue_store.sh` in both storage modes, `scripts/test_queue_https.py` and `python -m scripts.qualify_queue`. The browser suite uses Playwright Chromium, Firefox and WebKit and provisions capped tmpfs mounts. The large and endurance scenarios provision independent capped ext4 filesystems. See the [native workflow](../.github/workflows/publish-container.yml) for the complete gates.

Independent ChatGPT and owner review precede further release action. The next product-development milestone is 005, major conversion format expansion. [Qualification plan](004b-queue-qualification.md)
