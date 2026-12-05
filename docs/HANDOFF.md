# Convert-A-Tron development handoff

Milestone 005A adds nine image formats through the shared registry and replaces the Ubuntu FFmpeg runtime with an authenticated upstream build. Read the [image expansion and qualification notes](005a-advanced-images.md), [capability matrix](CAPABILITIES.md), and [FFmpeg prerequisite](005a-ffmpeg.md). The stacked draft begins at exact [PR #11](https://github.com/endless1233214/Convert-A-Tron/pull/11) head 91378fd0bb10949ea93aebc900a4bad591eddc61. The nine ZIPs and index from its [native qualification](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47528443418) were verified in the owner NAS archive. The 005A draft holds the candidate revision, latest native run, digests and review status.

Continue from the 005A draft after independent review. Qualify HEIC output and explicit animation preservation next. Production deployment, latest, package visibility, publication and upstream catalog submission require separate owner approval.

## 004B-5 history

Milestone 004B-5 completes the review corrections and exercises the opt-in batch workflow under sustained load, large transfers and recovery. See the [release-readiness matrix](004b-5-final-qualification.md), [deployment profiles and lifecycle procedure](DEPLOYMENT.md), [batch workflow](004b-4-batch-workflow.md), [queue design](004b-queue-architecture.md), [storage and HTTPS setup](004b-2-durable-intake.md), and [supervised execution and recovery](004b-3-background-execution.md).

The 004B-5 stack starts at exact qualified [draft PR #10](https://github.com/endless1233214/Convert-A-Tron/pull/10) head `50db9cbc0b5d805a540280915d01468acffc2377`. The owner NAS preserves all six ZIPs from [run 47521082197](https://github.com/endless1233214/Convert-A-Tron/actions/runs/47521082197) in `Convert-A-Tron-artifacts/m004b4-47521082197`. Its `VERIFICATION.md` binds the ZIPs and independent reports to their manifests and the offline reproduction `sha256:f9d4bbe97db19269bc2f7ba497504b6ec7aa58496fc7aedd87e47981ad1cf405`. Earlier evidence stays in its original NAS directories. The stacked PR description holds the 004B-5 source revision, CI run and image digests when available.

For local Linux qualification, build an isolated image and pass its tag to `scripts/test_supervision.py`, `scripts/test_queue_store.sh` in both storage modes, `scripts/test_queue_https.py` and `python -m scripts.qualify_queue`. The browser suite uses Playwright Chromium, Firefox and WebKit and provisions capped tmpfs mounts. The large and endurance scenarios provision independent capped ext4 filesystems. See the [native workflow](../.github/workflows/publish-container.yml) for the complete gates.

Independent ChatGPT and owner review precede further release action. The next product-development milestone is 005, major conversion format expansion. [Qualification plan](004b-queue-qualification.md)
