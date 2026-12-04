# Conversion API

Use a trusted private instance. File content is identified in a bounded worker; filename and MIME are hints. Keep tokens out of URLs, logs and persistent browser storage.

1. Send multipart `file` to `POST /api/identify`. Its JSON reports `status`, canonical `format`, `characteristics`, optional mismatch `warning`, and compatible `options` with edge IDs, output IDs and fidelity. If no output is available, no job is retained. A recognized file with options returns `upload_token`, `expires_in` and an HTTP-only, same-site owner cookie. Use a cookie jar for an API client.
2. Send `POST /api/staged/convert` with the same cookie, `Authorization: Bearer <upload_token>` and `X-Conversion-Output: <destination>`. No request body is needed. The response downloads the artifact. A valid execution attempt consumes the lease. An incompatible output returns 400 and leaves the original lease until its deadline.
3. Send `DELETE /api/staged` with the same cookie and bearer token to discard an unused upload. Expired, consumed, missing and mismatched-owner tokens return 404 uniformly.

`POST /api/convert` remains a one-request multipart upload and download; send `file` plus one `output_format`. It now decides compatibility from content, so a valid upload with no extension can work, and an incompatible pair with a misleading extension is rejected after inspection. A globally invalid output fails before staging. Successful downloads may carry `X-Convert-A-Tron-Warning`.

`GET /api/capabilities` exposes the engine and edge registry, aliases, MIME hints, preview options, and limits. Use the options from a particular identification response to offer outputs for that file. PDF merge, PDF-to-PNG and image metadata-removal endpoints remain available. Built-in API schema is available at `/docs`.

Multipart limits return 413; admission pressure returns 429; unsupported or malformed content on direct routes returns 422; worker deadlines return 504; storage exhaustion surfaced by the filesystem returns 507. For probe-only requests, usable identification statuses are `identified`, `unknown`, `unsupported`, `ambiguous`, `malformed`, `encrypted`, and `unavailable`. These distinguish probe results rather than promising validation of all embedded data.
