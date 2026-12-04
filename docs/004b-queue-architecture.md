# Milestone 004B queue architecture decision record

**Status** Architecture conditionally approved at `5fb144090429fb762cbaf20ae45b0ea196a7d555`. The approved implementation scope is 004B-1, covering execution supervision and disposable qualification. The durable queue waits for independent review. The starting revision is `bdf27460de7ba2237202cdf276bae96d2d38c4d9` ([Milestone 004A](https://github.com/endless1233214/Convert-A-Tron/pull/5)).

## Decision

Use Python's SQLite binding for job metadata and keep file bytes on the qualified single-host Linux scratch mount. Run one API process, one scheduler and one serialized database executor per store. Retain 004A's exclusive mount lock, bounded multipart intake, directed edge registry, subprocess limits, mandatory Landlock, and descriptor-backed downloads. The design adds no service or runtime dependency. Use one queue store per instance. A shared database or horizontal scheduling would need a separate design.

Use `journal_mode=DELETE`, `synchronous=EXTRA`, foreign keys, a bounded busy timeout and a dedicated database thread with a bounded request queue. All SQL transactions are short. A write that tests a limit or state and changes ownership uses `BEGIN IMMEDIATE`, then commits before starting any file or process I/O. Bulk sweeps work in bounded pages. Reads finish before sending network responses. Rollback journaling suits a single connection with small transactions and keeps journal budgeting straightforward. WAL can improve concurrent read/write throughput, but requires correct same-host shared memory and checkpoint management. Reconsider it only if measured queue contention warrants the added complexity. SQLite gives atomic multi-row state and reservations. A filesystem-only queue would require a separate transaction log for batch membership, claims, quota and idempotency. [SQLite atomic commit](https://www.sqlite.org/atomiccommit.html) · [SQLite pragmas](https://www.sqlite.org/pragma.html#pragma_synchronous) · [SQLite WAL](https://www.sqlite.org/wal.html)

- **Durable disk** Opt in on a dedicated, hard-capped, private Linux filesystem. Apply 004A's mount, ownership, permissions, nested mount and capacity checks. Start qualification on capped ext4. Require evidence for locking, flush, rename and crash recovery before accepting other mount types for the durable queue, including locally mounted ZFS datasets. Reject SMB, NFS, WSL DrvFS and unbounded volumes. Dev SQLite belongs on WSL2 ext4. NAS evidence storage is independent of the live queue.
- **Volatile tmpfs** Keep the existing default behavior. If explicitly enabled, the same queue code can run on correctly sized tmpfs with its own count, byte and memory budgets. It survives only as long as the same backing store survives. A replaced or restarted container that receives a fresh mount starts empty. The UI exposes the active mode. Legacy scratch remains supported for 004A routes.
- **Isolation** Queue workers reuse the Linux mandatory filesystem sandbox, filtered worker environment, process limits and seccomp policy. The durable queue also depends on positive worker-tree termination and whole-container supervision, described below.

## States and transitions

A batch is an ordered collection of independent jobs with an owner and a cancellation marker. Status and counts derive from its members. An uploaded job represents one file and may select one direct edge and produce one retained result. Repeating a conversion after success requires a new upload. An interrupted job may expose one explicit retry while its input is retained. No automatic edge chaining or batch-wide conversion transaction.

```mermaid
stateDiagram-v2
    [*] --> uploaded: intake committed
    uploaded --> identifying: claim probe
    identifying --> ready: valid options
    identifying --> failed: unsupported or probe error
    identifying --> interrupted: fenced service loss
    interrupted --> uploaded: retry probe once
    ready --> queued: accept direct edge
    queued --> running: claim execution
    running --> completed: publish committed
    running --> failed: engine or finalization error
    running --> interrupted: fenced service loss
    interrupted --> queued: explicit owner retry
    uploaded --> cancelled
    identifying --> cancelled: after reap
    ready --> cancelled
    queued --> cancelled
    running --> cancelled: after reap
    interrupted --> cancelled
    uploaded --> expired
    ready --> expired
    queued --> expired
    completed --> failed: inconsistent result on recovery
    completed --> expired
    failed --> expired
    cancelled --> expired
    interrupted --> expired
    expired --> [*]: purge tombstone
```

| From | To | Trigger and guard | Recovery |
|---|---|---|---|
| No visible job | Uploaded | Bounded multipart request finishes. Persist all accepted part files, then insert the batch and its ordered jobs atomically. | Discard incomplete intake after the old lifetime is fenced. A committed intake can be rediscovered by idempotency key or owner listing. |
| Uploaded | Identifying | Claim a probe slot and workspace. Record attempt and fence before spawning. | A lost probe moves to interrupted after fencing and cleanup. |
| Identifying | Ready or failed | Verify bounded probe metadata after reaping. Retain input if the registry offers an available direct edge. Keep a sanitized failure code otherwise. | Ready survives. A failed probe retains metadata briefly and releases input after deletion. |
| Ready | Queued | Owner submits an available direct edge for the stored identification and current registry. Reserve a queue entry and set a deadline. | Preserved. Revalidate the pinned edge and policy before execution. |
| Queued | Running | Atomic claim of execution capacity, the attempt and output workspace. | A lost attempt moves to interrupted after fencing and cleanup. |
| Running | Completed or failed | Check the attempt fence and cancellation flag. Publish only a validated, synced file after reaping. Engine errors, invalid output and deadlines are failures. | Completed survives only with its matching finalized result. A mismatched or missing object becomes unavailable, with a sanitized failure and cleanup. |
| Completed | Failed | Reconciliation proves a committed result is missing or inconsistent. Revoke visibility and mark remaining objects for cleanup. | Only a sanitized consistency error is retained. |
| Uploaded, ready, queued, interrupted | Cancelled | Owner cancellation wins the state update. Revoke pending work and mark files for cleanup. | Persist cancellation and resume deletion. |
| Identifying or running | Cancelled | Commit `cancel_requested` while still active, terminate and reap, then commit cancelled. | Cancellation wins over recovery or finalization if recorded first. |
| Identifying or running | Interrupted | Runtime loss after confirming the old worker lifetime ended. Discard the old attempt before taking another claim. | Retry a probe once after interruption within its original deadline. A conversion can be explicitly retried once into a new attempt if storage, edge and deadlines allow. No automatic conversion retry. |
| Uploaded, ready, queued or interrupted | Expired | Wait/selection/retry deadline reached. An active stage uses its own bounded timeout and requests termination before cleanup. | Persist expiry and resume deletion. |
| Completed, failed, cancelled | Expired | Retention deadline or explicit completed-result deletion. Revoke new downloads immediately. | A pre-existing bounded stream may finish before reclamation. |
| Expired | Purged | Remove minimal owner-bound tombstone after its brief TTL and all cleanup liabilities clear. | No discoverable record remains. |

A request cannot skip transitions. `cancel_requested` and the publication phase are flags on an active state, and batch cancellation sets its marker and updates all eligible jobs in one short transaction. A completion committed first remains downloadable until explicit deletion or expiry. Once intake commits, browser disconnects only close the request or stream.

## Record layout

Proposal for schema version 1. Integer durations and bytes are checked and bounded. Times on disk are UTC epoch milliseconds. Use a monotonic clock for live wall-clock timeouts and lease watchdogs. Persist absolute deadlines, clamp recovery against elapsed downtime and the last trusted service time, and fail closed on a large backward clock jump until time is corrected. Recovery never extends a fixed maximum retention deadline.

| Table | Fields and constraints |
|---|---|
| `owners` | Random 128-bit public `id` primary key. `created_at`, `expires_at`, nullable `revoked_at`, `last_dispatched_seq`. Owner caps count every active session and its liabilities. |
| `owner_credentials` | `owner_id` FK, `generation`, unique 32-byte `proof_digest`, `valid_until`. Primary key `(owner_id, generation)`; at most current plus brief previous proof during rotation. |
| `batches` | Random 128-bit `id`, `owner_id` FK, `created_at`, nullable `cancel_requested_at`, `purge_after`. Unique `(owner_id, id)`. |
| `jobs` | Random 128-bit `id`, composite FK `(owner_id, batch_id)`, unique `(batch_id, ordinal)`. State, version, bounded display name and probe JSON, edge ID and execution-policy revision, public error code, cancellation time, creation/queue/expiry times, latest attempt number, retry counters. Clear display and probe data at expiry. |
| `attempts` | `(job_id, number)` primary key, kind (`probe` or `convert`), random generation/fence value, supervisor epoch, claim and lease deadlines, outcome, nullable end time. One live attempt per job enforced by a partial unique index. The supervisor renews an active lease only while its controlled launcher is responsive, with renewals bounded by the attempt deadline. A lease deadline triggers termination and never authorizes a second claim by itself. |
| `storage_entries` | Unique generated object key plus owning job or incoming request, verified category (intake, input, probe/convert workspace, result, optional ZIP), expected length and SHA-256 for canonical inputs and results, reserved bytes, cleanup flag. Retain rows through deletion and accounting reconciliation. Charge unrecognized contents separately until they are removed or an operator repairs the store. |
| `operations` | `(owner_id, scope, request_key)` primary key, canonical request metadata fingerprint, status, associated batch/job IDs and expiry. Scope binds method, route and target. No credentials or upload bytes. |
| `queue_meta` | Store UUID, schema version marker and migration metadata, dispatch sequence and last trusted timestamp. Store/supervisor generations are distinct. Set SQLite `application_id` and `user_version`. |

Index active jobs by owner and state, queue eligibility by owner and FIFO sequence, expiry by deadline, and pending storage by cleanup flag. Keep compact attempt history bounded to the permitted attempts per job. No listeners keep database cursors open. An unexpected database version, integrity failure, unsafe path or unbounded inconsistency keeps the queue unavailable with a sanitized startup error. No automatic database recreation over existing job bytes.

## Files and commit boundaries

```text
/data/                          verified private mount and instance lock
  jobs/                         existing 004A request-owned scratch and sweeper
  queue-v1/                     service-owned, private, outside the legacy sweep
    state/queue.sqlite          separate control mount with rollback journal
    incoming/<request>/        generated .part files
    inputs/<job>/input          immutable to workers
    attempts/<job>/<attempt>/  worker-writable, never reused
    results/<job>/output        service-published, generated name
    quarantine/                bounded, inaccessible to clients/workers
```

Keep `state/` on an independently capped local control filesystem, with its own block and inode supply. Verify both mount boundaries and run the database on the control filesystem. Separate the worker-visible workspace from control storage, the canonical input and finalized output. Each attempt needs enforceable byte and inode limits, such as a qualified per-project quota or an independently capped workspace mount. A filesystem-wide data cap limits the entire data store but allows one attempt to exhaust it. Set finite database page, record and TOC budgets; budget a full dirty-page rollback journal plus filesystem metadata and directory entries at the database size ceiling. Verify exhaustion and cleanup on disposable filesystems before enabling durability. If data is full, stop intake, retain cleanup liabilities on control storage, reap all writers, unlink known objects and reconcile before reopening. If control storage is full or unavailable, fail closed and require operator repair. Reservations alone provide no guaranteed control headroom.

Roots are opened and checked by the service. Use dir-relative operations and `O_NOFOLLOW`, verify mount/device, type, UID, link count and expected sizes, and reject symlinks and unexpected names. IDs and canonical edge choice generate disk paths. Client names are presentation metadata only. Workers receive read-only Landlock access to their exact input file and read/write access to their own attempt. Keep queue data, other jobs, keys and service descriptors outside the worker allowlist. Engine adapters that insist on a particular filename or path must use a generated input filename and qualify against this layout, including LibreOfficeKit. Reuse validation and output checks. Carry no writable descriptor to retained input or finalized output into a worker.

1. **Intake.** Reserve bytes, request/owner/batch counts and an idempotency record before reading. Stream into generated files on the data mount, measure actual lengths and SHA-256 while writing, close writers, sync each input, rename within the mount and sync affected directories, including newly created parents. Commit batch, jobs, actual reservations and accepted intake operation together. Before commit, files are invisible and reclaimable. After commit, a dropped response can be recovered via the same owner and key. Reject the whole malformed multipart request and reclaim its partial files. Probe outcomes are independent once the batch exists.
2. **Claim.** In one transaction verify eligibility, reserve planned workspace, and persist the attempt number, fence and supervisor generation. Create and sync the attempt directory before launching. A failure anywhere before launch remains an uncompleted claim and is repaired or failed; recovery checks the durable record and launcher lifetime.
3. **Publish.** Reap the entire attempt tree. Open and validate the candidate by descriptor, including output type and signature. Hash the candidate through the validated descriptor. Verify it still matches the directory entry, sync the file, rename to a service-only destination on the same mount without replacing any existing destination, and sync source and destination directories. For a separately mounted workspace, reserve the additional bytes and copy via the pinned result descriptor to a generated temporary file on the result filesystem, verify its digest, sync it, then rename there. Release the workspace only after its own cleanup. Then compare-and-set completion with the same fence, cancellation check, output length, fingerprint and TTL in one transaction. If cancellation or a failed commit wins, remove the unreachable final file via the recorded cleanup liability. Recovery never promotes a file found without a committed completed row. If a committed result is unavailable during reconciliation, deny it and record a consistency failure.
4. **Reclaim.** Commit visibility revocation and cleanup liability first. With worker fencing and no active download pins, unlink and sync affected directories. Then release bytes and clear the liability in a transaction. Death after unlink repeats an idempotent cleanup. Deletion errors keep the liability charged. Bounded quarantine uses the same backing cap and is never downloadable; safely delete app-owned inconsistent objects once fenced. A directory that cannot be validated is left untouched and closes queue admission until operator inspection.

Record the canonical SHA-256 and size at commit. Recovery and first use after startup verify the expected object type, identity, size and digest through the same pinned descriptor. Verify inputs before dispatch and outputs before authorizing download, with a separate bound for concurrent full-file verifications. A future verified-descriptor cache may avoid repeated hashing only if immutability and invalidation are established. Hash in bounded chunks and recheck descriptor metadata before committing or opening the stream. Mark a mismatch as a consistency failure and keep independent cleanup liabilities. Never substitute another input or result.

No database transaction spans file I/O or a response. Use unique paths and short per-job service locks to coordinate live request, publisher, stream-open and cleanup code. A process restart loses memory pins only after all old stream/file holders have exited. Sync failures and unusable results fail closed.

## Worker lifetime and restart

Use a trusted per-attempt launcher outside the worker process group. It is a Linux child subreaper and starts the worker as a new session/process group. The launcher forks its direct child, which calls `setsid()` and acknowledges its new group before entering the sandbox. The child PID is its PGID. Observe exit with `waitid(..., WNOWAIT)` and keep the leader unreaped through the final group signal. A held pidfd may detect exit and still says nothing about descendants. If the worker exits first, kill the anchored group even when the leader returned zero. Only after final group termination is issued may the launcher reap the leader and all descendants adopted by the subreaper, until `waitpid` reports `ECHILD`. With the group and namespace escape restrictions inherited, that proves the attempt tree is gone. Cancellation and timeout remain unsuccessful even if a worker concurrently exits zero. Missing acknowledgement, failed group signaling, failed or indeterminate reaping and loss of the launcher require container teardown before reuse. The launcher reaps descendants until there are no children, returns a bounded status over a private control channel, and never opens the database or accepts client commands. Preserve 004A's parent-death signal, seccomp restrictions on group/namespace changes, sanitized environment and resource limits. On cancellation or timeout stop the entire group, with a short bounded grace followed by SIGKILL, and require positive reaping before publish, cleanup or redispatch. If the launcher exits unexpectedly or quiescence cannot be proven within the stop budget, fail the service and let the container lifetime fence take effect. [Linux child subreaper](https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html) · [Linux parent-death signal](https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html)

The private container PID namespace is the hard-crash fence. Keep the API the sole foreground child of Tini with no in-place API respawn, Uvicorn multi-worker mode, host/shared PID mode or independently supervised worker pool. API death ends the container lifetime; a Docker-managed restart may reconcile only after runtime teardown of the previous namespace. A replacement with the same store must use sequential stop/wait and start, with the old container confirmed stopped. A database lease or released flock proves neither quiescence nor safe replacement. Default a dirty shutdown to operator-mediated recovery. Automatic recovery requires deployment-specific evidence that the trusted runtime enforces sequential teardown and startup of the whole private PID namespace and storage instance. A lock, new PID/epoch or elapsed lease alone proves none of this. A trusted offline operator issues an approval only after observing previous teardown. Write it outside worker-accessible storage, on a protected control path. Bind it to the store UUID, exact dirty epoch and a one-use nonce. Atomically consume the nonce while holding the mount lock; reject a missing, stale, replayed or mismatched approval. Keep approval verification and the consumed record in protected control storage. Authenticated recovery authority belongs to the operator or a deployment-specific, separately qualified verifier. The service gets no Docker socket or host control APIs. Require native fault-injection evidence on the supported runtime before enabling automatic durable recovery. Keep the mount dedicated and frontend readiness closed until reconciliation finishes. [PID namespace lifetime](https://man7.org/linux/man-pages/man7/pid_namespaces.7.html) · [Docker stop semantics](https://docs.docker.com/reference/cli/docker/container/stop/)

Landlock ABI 3 provides the required filesystem rights, including truncation mediation. ABI 5 adds device ioctl restriction, and ABI 6 adds outside abstract Unix socket and signal scoping used by the baseline. On ABI 3–5 maintain container-private namespaces and assume a same-UID worker can interfere through signals or IPC not covered by the sandbox. Preserve non-dumpable service and worker processes. Supervision should treat worker interference as a service failure, and cannot promise API availability against a compromised parser. Review the launcher’s trusted descriptors and cross-job filesystem boundary with benign isolation canaries on both architectures. [Linux Landlock reference](https://docs.kernel.org/userspace-api/landlock.html)

Take the instance lock, establish recovery authorization and fence old execution before any cleanup. Then, validate the store, resolve cleanup liabilities and interrupted attempts, and validate live input/result entries. Rebuild all retained and reserved counts from the bounded durable ledger and verified files. Drop accepted-but-abandoned admission reservations after their cleanup. Apply elapsed expiry. Ready jobs and queued claims with intact inputs remain visible; completed outputs retain owner access. Fail a queued job whose pinned execution contract is unavailable rather than silently selecting a different conversion. Keep eligibility and liveness closed if accounting, schema integrity or the execution fence is uncertain.

See [API, authorization and scheduling](004b-queue-api-and-limits.md) and [implementation and qualification](004b-queue-qualification.md).
