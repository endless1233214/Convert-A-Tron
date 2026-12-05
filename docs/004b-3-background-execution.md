# Milestone 004B-3 background execution

The opt-in queue identifies accepted files in the background, takes an explicitly selected direct edge, and retains the committed output for an authorized native download. It accepts individual job actions through the API. The next checkpoint implements the [batch interface and scoped scheduling](004b-4-batch-workflow.md). Default deployments continue to use the legacy converter.

## State and execution

After an intake commits, `uploaded` may enter `identifying`. Known content with an available direct edge becomes `ready` with trusted characteristics, options and filename warnings. Unsupported inputs reach a terminal failure. Scheduling persists the capability edge, output format, policy revision and enqueue time. Only that edge is executed. The scheduler rotates owners, orders each owner's eligible work by acceptance or enqueue, and alternates probe and conversion opportunities. It skips resource-blocked work until the workspace or output reservation becomes available. API mutations wake the runner, and a two-second fallback reconciles expiry and external capacity changes.

A claim atomically records the attempt generation, owner/job, execution epoch, reservation and selected capability. Before launch the runner checks the retained input fingerprint and current authorization, and it then uses the [trusted retained-input supervisor](004b-1-execution.md). There is one workspace regardless of the legacy worker limit. A cancellation request on an active job is durable intent and stays visible until positive reaping. Its transaction wins over any later publication. Revocation and expiry also close queued work and prevent publication. An already completed result is handled through deletion, expiry or owner revocation.

Result publication keeps the candidate private through output validation, a bounded cross-filesystem copy, fingerprint verification and file/directory synchronization. The visibility transaction rechecks authorization, dates, cancellation, capability, claim, generation and execution epoch. An unrelated, positively fenced failure leaves previously committed results available. Uncertain termination shuts down the foreground, leaving reservations and files charged for the next authorized recovery. A browser disconnect affects only its transfer or request lifetime.

A clean service stop terminates and reaps active work before recording the clean epoch. Dirty startup follows [operator-mediated recovery](004b-2-durable-intake.md). An interrupted probe retries once within the original input deadline. An interrupted conversion allows one owner-authorized retry of its original edge. Recovery expires old records before admitting work and verifies the retained inventory. Schema v2 migrates v1 in a single transaction. Use a consistent copy of the whole stopped store for rollback to a schema-aware build; a v1 binary cannot open v2 metadata.

## Owner API

All methods use the earlier dedicated HTTPS hostname, private owner cookie and origin rules. Mutations use `X-Queue-Request: 1` and the configured Origin. Keys for initial multipart ingestion retain their previous scope. URLs contain public owner/job identifiers only.

| Method and path under `/api/queue/owners/{owner}` | Behavior |
|---|---|
| `GET /batches` and `GET /batches/{batch}` | List owned batches and show each member's independent state. |
| `GET /jobs/{job}` | Read identification options, selected edge, deadline, cancellation intent and error code. |
| `POST /jobs/{job}/schedule` | Queue one edge from `X-Conversion-Edge`. Repeating the same selection while it is queued returns that request's existing state. |
| `POST /jobs/{job}/retry` | Spend the single retry after an interrupted conversion. A later replay returns a conflict. |
| `POST /jobs/{job}/cancel` | Cancel waiting work or commit intent for an active attempt. |
| `GET /jobs/{job}/result` | Stream the committed attachment after owner and integrity validation. |
| `DELETE /jobs/{job}/result` | Revoke subsequent opens and retire the result when existing authorized pins close. |

Downloads are full-body native attachments with a sanitized filename, `Content-Length` and `Cache-Control: no-store`. The same pinned descriptor is fingerprinted and streamed. There are four global slots and two per owner. Transfer uses a monotonic deadline of at most 30 minutes and a 15-second send-idle limit. Owner revocation closes in-flight streams. Explicit result deletion permits existing authorized streams to finish within their deadlines. Range requests return 416.

## Storage and deadlines

Disk mode requires three independent capped ext4 filesystem roots, with one privately writable workspace. The same separation can be qualified on tmpfs for volatile use. The data mount keeps conservative headroom for one output. Planned output size is bounded by the existing output cap, one-third of usable workspace capacity, and one-quarter of data capacity, rounded down to MiB. The scheduler reserves three output sizes of workspace for a conversion and separately charges destination bytes. Materialized blocks are subtracted from outstanding physical promises. Kernel block and inode ceilings remain authoritative. Completed input bytes are retired after the result commit. Control metadata and its rollback journal retain independent capacity.

Execution and transfer timers use monotonic time. Authorization and persisted expiry use a wall-time estimate bounded by monotonic progress and the last committed timestamp. Material backward movement closes admission. Forward jumps apply expiry recovery before claims and access.

## Qualification boundary

Native CI exercises the full retained-worker matrix, existing conversion routes, HTTPS reverse proxy, storage and crash harness, audits, SBOMs and immutable registry rehearsal. Fault injection includes disposable container termination and repeated recovery. Actual appliance lifecycle, VM-level hard-shutdown proof, full multi-gigabyte conversion and output transfer, long ARM64 endurance, and final release qualification remain separate.
