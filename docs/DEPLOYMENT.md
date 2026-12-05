# Disposable deployment qualification

No production or appliance management credentials are needed for Linux CI. The application image never receives a Docker socket, host management endpoint, privilege escalation or unrelated storage. Runtime requires Linux Landlock ABI 3 or better, enabled and allowed by the daemon/kernel's security profile. A successful health page alone does not prove the conversion sandbox works; run a benign conversion. Do not bypass the sandbox to make older hosts work.

## Opt-in queue qualification

The queue requires its dedicated HTTPS transport, separate capped filesystems, a private PID namespace and operator-mediated dirty recovery. Existing deployment samples continue to describe the default converter. Review the disposable ext4, tmpfs and reverse-proxy qualification before preparing any queue deployment profile. [Queue deployment constraints](004b-3-background-execution.md) · [Batch interface and qualification](004b-4-batch-workflow.md)

## Scratch options

- For bounded tmpfs use the catalog staging definition or a private Compose file with `SCRATCH_MODE=tmpfs`, a 0700 sized `/data` mount owned by 568:568, and separately sized upload spool. Budget the retained bytes and concurrent workspace within mount and container memory limits. No host data mount is needed.
- For disk use [compose.disk.yml](../compose.disk.yml). On an authorized **disposable** host, provision one private, independently capped filesystem or dataset. Use a 0700 root owned by service UID/GID 568 (or the corresponding host-mapped IDs), no nested mounts and no other users or apps. Prefer a filesystem-wide cap or a dedicated dataset hard quota; include snapshot/descendant usage in the total where relevant. Leave free headroom for the pool and filesystem metadata. Confirm the mount exists as a real backing filesystem on the Docker host, and verify effective capacity/free bytes inside the app before testing. `DISK_MOUNT_LIMIT_MB` is a check, not a quota-setting command.
- The disposable CI provisioner `scripts/test_disk_scratch.sh` allocates a private loopback ext4 filesystem of finite size. Do not run it on a production NAS. Network mounts, ordinary unbounded named volumes, and dataset mounts whose visible capacity does not reflect the hard limit are not the qualified disk profile. [OpenZFS quota documentation](https://openzfs.github.io/openzfs-docs/Basic%20Concepts/Datasets/Quotas%20and%20Reservations.html)

## Actual GUI lifecycle (requires owner-authorized disposable hosts)

1. Record appliance/Dockge and kernel versions, Landlock ABI, architecture, initial free capacity, effective quotas, available memory, and two approved immutable digests accessible by the test host. Create a non-production stack name and port. In [TrueNAS Install via YAML](https://apps.truenas.com/managing-apps/installing-custom-apps/), use the rendered tmpfs Compose or the explicit disk profile with environment values substituted. In [Dockge](https://github.com/louislam/dockge), use a disposable stack with an immutable image and a separate stack directory. Only the manager, never the application, uses its Docker socket.
2. For each storage mode install, verify the running manifest/platform, UID/GID, mounts and limits, open the portal/test port, run a benign conversion and confirm worker isolation. Change a benign limit and apply edits. Restart; verify old leases fail and job cleanup occurs.
3. Upgrade by selecting the new immutable digest in the UI, confirm the new manifest and test the same health/conversion. Roll back by reapplying the prior immutable digest/configuration. Use [TrueNAS management documentation](https://apps.truenas.com/managing-apps/managing-installed-apps/) for the available lifecycle controls.
4. Stop and uninstall only the disposable app/stack. Verify external scratch remains under operator control and unrelated data and services are unchanged. Record whether volatile state was discarded, which external files remain, and how any retained test data was removed.

The catalog renderer test exercises generated Compose only. The image and CDN icon are still placeholders, with no upstream submission. A passing Compose check is not a verified install, edit, restart, upgrade, rollback, or uninstall in either management UI.
