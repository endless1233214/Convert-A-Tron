# Milestone 004B-1 execution supervision

The production API continues to use the 004A adapters and request-based execution. This checkpoint adds dormant Linux primitives and an opt-in test harness. It does not provision a persistent queue, expose a new endpoint, or import any existing staged uploads.

## Execution contract

The foreground service is the sole child of Tini in a private container PID namespace. Configure the runtime without PID namespace sharing, API reloading or in-place respawn. The foreground guard checks the Tini executable and immediate process topology. The trusted container operator controls the actual namespace and volume configuration. The harness also tries starting in a shared PID namespace, from a nested service and by replacing the foreground process with `exec` at the same PID while an old launcher is paused. Launches require an open, dirty lifetime so the recovery gate also applies across that same-PID replacement.

Each attempt starts a trusted launcher with a private cancellation pipe. The launcher becomes a child subreaper and forks a direct worker. The worker creates its session before acknowledging the group identity. The launcher observes worker exit with `waitid(WNOWAIT)`, signals the group while the original leader is unreaped, and then drains its children until `ECHILD`. Cancel and timeout escalate to SIGKILL after a bounded grace. Losing the launcher, missing its trusted terminal acknowledgement or failing to prove quiescence latches a fatal supervision error. It prevents further launches, clean shutdown records and result promotion. The foreground caller must exit and let the runtime terminate the namespace before anyone reclaims that workspace. A pidfd, numeric PID and elapsed lease are individually insufficient. [Linux waitid](https://man7.org/linux/man-pages/man2/waitid.2.html) · [PID namespace lifetime](https://man7.org/linux/man-pages/man7/pid_namespaces.7.html)

Workers have read-only Landlock access to one retained input and write access to their own newly created attempt directory. Worker launch passes no reference to the control mount or finalized output directory. On ABI 3–5 the retained-worker profile also blocks socket creation and signal sending with seccomp. This addresses the absence of ABI 6 abstract Unix socket and signal scoping and prevents worker-to-worker descriptor transfer through sockets. The process runs non-dumpable, with a sanitized environment and inherited 004A restrictions. Qualify real adapters under this stricter profile before using it in the queue. Keep host credentials and sockets out of the container. [Linux Landlock](https://docs.kernel.org/userspace-api/landlock.html)

Only a positively reaped, successful attempt can open a candidate for promotion. The verifier keeps one descriptor, checks inode identity, owner, length, link count and signature, and hashes it in bounded chunks. It can compare a previously expected fingerprint to detect equal-length corruption. It yields a pinned descriptor for future publication. This checkpoint does not publish or retain conversion files.

## Disposable recovery gate

The harness opens a private control directory, holds a single-instance lock, and writes a dirty epoch before launching work. A clean marker requires no outstanding or uncertain supervisor. The exact previous store UUID and dirty epoch must match a trusted offline operator approval. Consumption and epoch replacement are one synced update. A stale or replayed approval fails. In the harness, the host controller issues approval only after Docker confirms the old foreground/container stopped and the old marker has stopped changing. The app receives no Docker socket or credentials. The harness does not claim a generic automatic restart attestation. The future queue may automate recovery only after qualifying ordered old-container teardown and exclusive ownership for the specific configuration.

The test workspace uses a disposable 64 KiB, 32-inode tmpfs, independent of the control mount. The harness fills both limits and then writes to control storage. This proves the test layout and kernel enforcement. A durable ext4 or ZFS deployment still needs separately qualified hard limits for workspace blocks and inodes and independent control capacity sized for SQLite plus its rollback journal. No production startup path enables durable mode.

## Running the harness

```sh
python scripts/test_supervision.py convert-a-tron:qualified-amd64
```

Use the already-built candidate for the current native architecture. The script creates uniquely named disposable volumes and containers, with no network and randomized fixture state. It checks ordinary exit, failure, a live orphan after its group leader exits, timeout, cancellation, launcher and foreground death, whole-container termination, namespace guards, lock contention, stale leases, recovery replay, input and peer isolation, output integrity, and scratch exhaustion. CI adds the result to the existing image-bound regression evidence on both native architectures. An optional `--mount-current-source` development mode runs the checked-out supervision files read-only over a verified baseline image. That mode qualifies the local source/kernel combination and does not identify a new release image.
