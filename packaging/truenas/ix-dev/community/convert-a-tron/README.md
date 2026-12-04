# Convert-A-Tron

Convert-A-Tron converts supported file formats in your own container. The Web UI portal uses the selected private interface and port. The app needs authentication and HTTPS at a trusted reverse proxy before any public access.

Upload spools and job files use separate size-limited, memory-backed mounts owned by UID/GID 568. Successful and failed jobs are cleaned up when requests end. Abandoned job retention applies while the container is running. Restarting or recreating it clears both scratch mounts. Download results before updates. Configure the CPU, memory, upload, and scratch budgets for your NAS. Available memory is shared with the active workers and scratch contents.

The application image is selected through the catalog's versioned metadata, with the release tag bound to an OCI index digest. Roll back using the previous catalog app version and its recorded image digest.
