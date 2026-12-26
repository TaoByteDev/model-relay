# Network behaviour (NETWORK_BEHAVIOR)

Chinese original: `docs/NETWORK_BEHAVIOR.md`. Every outbound connection each component makes.

## 1. Server side (Ubuntu, the deb)

### 1. relay.py listening on 8080

- `LISTEN_HOST` default `0.0.0.0` = LAN + Tailscale. Set `100.x.y.z` to bind Tailscale only.
- Endpoints: `/healthz` (no auth), `/whoami`, `/v1/models`, `/v1/chat/completions`, everything else 404.
- `/healthz` returns `{ok, version, role, auth}` only - **never the upstream URL**.

### 2. relay.py -> upstream model

- One direction: whatever `UPSTREAM_BASE` in `relay.env` says.
- Headers sent: `Authorization: Bearer <real upstream key>`, `Content-Type`, `Accept`.
- Nothing else leaves the box from this path.

### 3. translate layer listening on 8081 (optional)

- Same rule: `TRANS_LISTEN` default `0.0.0.0`, same token table, same `/healthz` shape.
- Only exists while the translate service is running (`model-relay translate on`).

### 4. translate layer -> 8080

- Loopback or the LAN IP of the same machine, whichever `RELAY_URL` says (default `http://127.0.0.1:8080`).
- Carries `X-Relay-Internal`.

### 5. translate layer -> Google (off by default)

- `https://translate.googleapis.com/translate_a/single` only when `TRANS_BACKEND=google`.
- The text to translate goes in the query string (F-09). Nothing else is sent.

### 6. `sudo model-relay doctor` -> tailscale.com

- `doctor` may query `https://tailscale.com/api` style endpoints to report Tailscale state; **only when you run doctor**.
- No service ever calls it on its own.

### 7. `lan_ip()`

- Opens a UDP socket to a non-routable address to learn the local IP. No packet is actually sent.

## 2. Windows client (modelrelay.exe)

### 8. LAN scan (default behaviour, the most misunderstood one)

- On wizard start: `GET http://<each of 254 addresses>:8080/healthz`, 128 concurrent, ~2s timeout.
- Sends nothing but the request line and a `User-Agent`. No token, no prompt, no hostname.
- Skipped entirely when you use `modelrelay init -base ... -token ...`.

### 9. client -> relay (the address you configured)

- Health, model list, plain chat, streaming chat - the four self-checks.
- `Authorization: Bearer <your token>`.

### 10. fetching the certificate fingerprint (HTTPS first trust)

- One TLS handshake to the relay address, certificate read, fingerprint printed, connection closed.
- Verification is skipped **for this one fetch only**; the saved fingerprint is then enforced on every later connection.

### 11. connections that do not exist

- No auto-update, no telemetry, no crash reporting, no analytics, no ad SDK, no DNS lookup to the author.

## 3. Related but outside the project

- Tailscale's own traffic (WireGuard, DERP) is Tailscale's business.
- The upstream model service's own outbound calls are its business.

## 4. One-line summary

Four destinations in total: your relay, the intranet upstream, the LAN `/healthz` scan, and (only if you
enable it) Google Translate. Nothing else.
