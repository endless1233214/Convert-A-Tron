# TrueNAS Community Apps staging package

The app definition follows the TrueNAS Community train layout. This directory is maintained in Convert-A-Tron for local qualification and review. [Official contribution guide](https://github.com/truenas/apps/blob/master/CONTRIBUTIONS.md)

The renderer is tested against TrueNAS Apps source revision `bc2737dfe9b0ea3e7b88af58f1e0e836c2e8ebac`, library 2.3.22. CI stages and renders both value sets with the pinned upstream validation image and uses the qualified index in a disposable loopback registry. Generated templates and metadata belong to the staging checkout. The app runtime uses no host mounts or Docker socket. The validation helper receives only the temporary catalog checkout.

The image metadata in this package contains a **sentinel digest**. Replace it, and update the app and catalog versions, only when the owner has approved publication and the released tag and immutable OCI index digest are known. The assigned operator installs a specific catalog version. For rollback, use the previous catalog version and the image digest already associated with it. Files being processed live in bounded scratch space, so finish or download work before replacing the container.

Before upstream coordination, repeat the catalog checks against the then-current library and test on an authorized disposable TrueNAS host. Check for duplicates, prepare catalog metadata and test outputs with the current contribution tooling, and arrange the CDN icon URL with upstream reviewers. The local SVG is ready as a staging asset. The prospective CDN path is reserved in the metadata for review. GPU access and direct conversions from NAS datasets remain future work.
