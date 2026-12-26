# Data flow (DATA_FLOW)

Chinese original: `docs/DATA_FLOW.md`. One request, hop by hop, including the files written.

## 1. The whole chain

```
Windows/tool
   |  POST /v1/chat/completions  (Bearer token)
   v
[8081 translate.py]  optional
   |  only role=user text -> translation request
   v
[8080 relay.py]
   |  token check -> allowlist -> RPM -> forward
   v
upstream model service (intranet)
```

Without the translate layer, Windows talks to 8080 directly.

## 2. What each node actually does

### (1) user -> 8081 (`translate.py`)

- `POST /v1/chat/completions` only; everything else 404.
- Token must be in `/etc/model-relay/tokens` (same table as 8080), otherwise 401 and **nothing goes upstream**.
- Reads the body (limit 32MB), parses JSON. With `MODE=off` or no Chinese with `MODE=auto`, the body is forwarded byte-for-byte unchanged.

### (2) where the translation call itself goes

| `TRANS_BACKEND` | Destination | Text leaves the machine? |
| --- | --- | --- |
| `upstream` (default) | the same upstream model via 8080 | no - intranet only |
| `google` (explicit) | `translate.googleapis.com` | **yes, to Google** |
| `none` | - | no translation at all |

Old configs saying `auto` are treated as `upstream` since 1.2.1.

### (3) 8081 -> 8080

- Internal call with `X-Relay-Internal: <key from /run/model-relay/internal.key>` (600, service user only).
- That header is dropped from user traffic and the quota is charged anyway if a client sends it (tested).
- Internal calls do not consume the user's RPM.

### (4) relay -> upstream

- Upstream URL and key come only from `relay.env`; the request cannot change them.
- Hop-by-hop headers, `host`, `authorization`, `x-api-key`, `content-length`, `accept-encoding` stripped; the real key is attached here.
- Client query string is forwarded as-is.

### (5) upstream -> relay -> 8081 -> user

- Status, selected headers and body pass back.
- `stream:true`: chunks are relayed with `read1()` as they arrive, `X-Accel-Buffering: no`.
- Translate layer translates the assistant delta sentence by sentence, re-emits `finish_reason` and `usage` itself.

## 3. What is written to disk

| File | When | Content |
| --- | --- | --- |
| `/etc/model-relay/relay.env` | install | upstream URL, upstream key, listen settings |
| `/etc/model-relay/tokens` | `token add` | name, token, allowlist, rpm |
| `/run/model-relay/internal.key` | service start | internal credential (recreated at boot, reused if present) |
| `/var/log/...` via journald | every request | `path model status bytes duration` + token fingerprint |
| `%AppData%\model-relay\config.json` | Windows pairing | base, token, model, pinned fingerprint |

**No prompt and no conversation content is ever written by the server.** There is no database and no cache.

## 4. What does not happen (each with its evidence)

| Claim | Evidence |
| --- | --- |
| The prompt is not logged | `tests/test_relay.py` asserts the prompt string is absent from captured logs |
| Full tokens are not logged | only `pin(token)` (6 hex chars) is ever formatted |
| No response body is cached | no cache module, no write path for bodies |
| No telemetry / auto-update | `grep -rn "http" relay.py translate.py` lists only the upstream and Google |
| Windows never sees the upstream key | it is only read from `relay.env` on the Linux side; no response field carries it |
