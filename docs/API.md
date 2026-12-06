# Conversion API

The optional dedicated HTTPS queue adds owner-scoped batch intake, background identification, shared compatibility preview, atomic scheduling, retries and retained downloads. The legacy endpoints below remain available in the default converter. [Queue API](004b-4-batch-workflow.md#batch-api)

Use a trusted private instance. File content is identified in a bounded worker; filename and MIME are hints. Keep tokens out of URLs, logs and persistent browser storage.

1. Send multipart `file` to `POST /api/identify`. Its JSON reports `status`, canonical `format`, `characteristics`, optional mismatch `warning`, and compatible `options` with edge IDs, output IDs and fidelity. If no output is available, no job is retained. A recognized file with options returns `upload_token`, `expires_in` and a distinct HTTP-only, same-site owner cookie for that lease. Use a cookie jar for an API client, including simultaneous first uploads.
2. Send `POST /api/staged/convert` with the matching cookie, `Authorization: Bearer <upload_token>` and `X-Conversion-Output: <destination>`. No body is needed for header clients. Native browser downloads instead POST the URL-encoded **body fields** `upload_token` and `output` to the same endpoint; never put them in the URL. The server streams the authorized descriptor with `Content-Length` and an attachment disposition, without aggregating the result in browser JavaScript. Successful admission consumes the lease once; 400, queued-capacity 429, and disk reservation 507 before claim do not. The browser can cancel its transfer; the same token cannot be resumed or replayed.
3. Send `DELETE /api/staged` with the same cookie and bearer token to discard an unused upload. Expired, consumed, missing and mismatched-owner tokens return 404 uniformly.

`POST /api/convert` remains a one-request multipart upload and download; send `file` plus one `output_format`. It now decides compatibility from content, so a valid upload with no extension can work, and an incompatible pair with a misleading extension is rejected after inspection. A globally invalid output fails before staging. Successful downloads may carry `X-Convert-A-Tron-Warning`.

`GET /api/capabilities` exposes the engine and edge registry, aliases, MIME hints, preview options, and limits. Use the options from a particular identification response to offer outputs for that file. PDF merge, PDF-to-PNG and image metadata-removal endpoints remain available. Built-in API schema is available at `/docs`.

Multipart limits return 413; admission pressure returns 429; unsupported or malformed content on direct routes returns 422; worker deadlines return 504; storage exhaustion surfaced by the filesystem returns 507. For probe-only requests, usable identification statuses are `identified`, `unknown`, `unsupported`, `ambiguous`, `malformed`, `encrypted`, and `unavailable`. These distinguish probe results rather than promising validation of all embedded data.

Storage counters are not persistent job state. A service restart invalidates staged tokens. Reverse proxies must not log request bodies, authorization/cookie headers, or buffer unbounded responses; configure upload/stream timeouts and private access.

## Per-file options

### Images

For direct or staged header clients, send one JSON object in the optional X-Conversion-Options header, at most 256 bytes. A native URL-encoded staged form can use the optional options body field. Use the edge's advertised option keys and characteristics.

| Option | Accepted value |
|---|---|
| quality | Integer from 1 through 100 for JPEG, AVIF, HEIC or lossy WebP |
| lossless | Boolean for WebP. Omit quality for lossless encoding. |
| strip_metadata | Boolean. Removes embedded metadata and the ICC profile. |
| background | Quoted #RRGGBB color for JPEG, PCX or Netpbm. Default is white. |
| frame | Zero-based frame or page index within the identified frame count. Default is 0. |
| preserve_sequence | Boolean for advertised animation and multipage routes. True requires multiple frames or pages and cannot be combined with frame. |

### Media

The identified edge's media_settings object lists available keys with typed choices or inclusive integer limits. For an alternate audio codec, use its settings entry in media_audio_settings. For example, WAV to Ogg can use audio_codec set to opus, audio_kbps set to 64 and channels set to 2. Tracks are zero-based among applicable streams of each type. Omitting a track selects the first applicable one. See the [media profiles](005c-media-conversion.md).

### Durable scheduling

For an individual queue schedule, send the same header with X-Conversion-Edge. A batch schedule accepts either the original edge ID string or an object with edge and options keys per job. Options are immutable once accepted and part of idempotency comparison. A retry reuses the saved options. Batch job status includes the exact `accepted_options` object. The browser exposes options per file and displays the accepted settings after scheduling and reload.