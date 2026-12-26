# model-relay

[中文](README.md) | **English**

Turn a model service sitting on a Linux box inside a company network into your own OpenAI-compatible endpoint. **Two packages and you are done.**

```
┌──────────────────────┐        LAN / Tailscale        ┌────────────────┐
│ Ubuntu (intranet)    │ ────────────────────────────► │ your Windows   │
│                      │                               │                │
│ upstream model       │   install .deb on Ubuntu      │ double-click   │
│ 10.x.x.x:8000        │   → prints two URLs + a token │ the .exe       │
│                      │                               │ → auto-discovers│
│ relay.py (single file)│   http://192.168.x.x:8080/v1  │ → 4 self-checks│
│ real key stays here   │   http://<host>:8080/v1       │ → paste anywhere│
└──────────────────────┘                               └────────────────┘
```

## Language / 语言

The default is **English**. To use Chinese, set `MR_LANG=zh`:

```bash
# Ubuntu: add one line to /etc/model-relay/relay.env
MR_LANG=zh
sudo systemctl restart model-relay model-relay-translate

# Windows: set it for the current user (new windows only)
setx MR_LANG zh
```

This only changes text a human reads: logs, HTTP error messages, wizard prompts.
API field names, JSON structure and status codes are identical in both languages.

## Download

Grab two files from Releases:

| File | Goes on |
| --- | --- |
| `model-relay_1.3.0_all.deb` | the Ubuntu box |
| `modelrelay.exe` | your Windows machine |

## Ubuntu: two steps

```bash
sudo dpkg -i model-relay_1.3.0_all.deb
sudo model-relay setup
```

`setup` asks three things: upstream base URL, upstream key, and which models are allowed
(press Enter on the last one to allow all). Then it prints something like:

```
=== installed, service is running ===

Base URLs for this relay:
  LAN      http://192.168.1.23:8080/v1
  remote   http://uncle-pc:8080/v1      (MagicDNS, works if Tailscale is installed)
  remote   http://100.88.12.34:8080/v1  (Tailscale IP)

Your token (name: tao):
  7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
  fingerprint ac2287 - logs only ever show these 6 hex chars
```

Other commands you will actually use:

```bash
sudo model-relay url        # print the URLs again
sudo model-relay token list # list keys (fingerprints only, never the token)
sudo model-relay doctor     # five-point connectivity check
sudo model-relay test       # three local tests
sudo model-relay status     # service state
sudo model-relay logs       # live log
sudo model-relay off        # stop and disable
```

## Windows: double-click

Double-clicking `modelrelay.exe` starts the pairing wizard:

1. **Scans the LAN** (~2s) and lists whatever answers; pick one.
2. Nothing found? Type the remote address (`uncle-pc`, or `100.88.12.34`).
3. Paste the token. If the relay uses HTTPS, the certificate fingerprint is printed first
   and you have to type `y` before anything is saved.
4. Four self-checks run: health, model list, plain chat, streaming chat.
5. All green -> config is saved, user environment variables are set, and it prints:

```
Base URL : http://192.168.1.23:8080/v1
API Key  : 7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
```

Paste those into Cherry Studio / ChatBox / Cline / any OpenAI SDK.

Command line also works:

```powershell
modelrelay.exe check        # run the self-checks again
modelrelay.exe show         # show current config
modelrelay.exe trust        # HTTPS cert changed: confirm the new fingerprint
modelrelay.exe init -base 192.168.1.23:8080 -token xxx
modelrelay.exe init -base https://uncle-pc:8080 -token xxx -ca my-ca.pem  # with a real cert
```

## Two ways in

| Situation | Address | Notes |
| --- | --- | --- |
| **Same LAN** (home, same WiFi) | `http://192.168.x.x:8080/v1` | Auto-discovered, no IP typing |
| **Remote** (you at school, box at work) | `http://<host>:8080/v1` or `http://100.x.y.z:8080/v1` | Tailscale on both ends, same account |

Both are **the same service**, usable at the same time. If a `tailscale0` interface exists when
you run `setup`, both URLs are printed; otherwise it prints the one-line install hint.

Tailscale dials out from inside, so **no public port, no firewall change on the company side**.

## Chinese in, Chinese out (translate layer, port 8081, optional)

8080 is a straight pipe: what you send is what the model gets. If the language does not match,
turn on the extra layer:

```bash
sudo model-relay translate on      # enable
sudo model-relay translate off     # disable
sudo model-relay translate         # status + address
```

That adds `http://192.168.x.x:8081/v1`:

- You type **Chinese** -> translated to English for the model -> answer translated back to Chinese
- You type **English** -> passed through untouched
- `tools`, `temperature`, `stream` pass through; **only the current user message text is touched**
- system / developer / historical assistant / tool messages are never touched
- Streaming is sentence-by-sentence, not saved up until the end

Backend is chosen in `/etc/model-relay/relay.env`:

| TRANS_BACKEND | Meaning |
| --- | --- |
| `upstream` | **Default.** The intranet model translates; text never leaves the company |
| `google` | Google's free endpoint: fast, no model quota, but needs internet |
| `none` | No translation, plain proxy |

> **Privacy: `google` must be enabled explicitly. Enabling it sends your raw text to a third party**
> (`translate.googleapis.com` sees every sentence you ask it to translate).
> The default `upstream` only travels inside your own intranet link.
> Old configs saying `auto` are treated as `upstream` since 1.2.1 - an upgrade never silently
> starts calling Google.

Both ports share **one token table**: a token that works on 8080 works on 8081, the per-minute
budget is a single ledger counted on 8080, and `token rm` kills both ports within 2 seconds
without a restart.

## Claude Code (check the prerequisite first)

Claude Code speaks Anthropic `/v1/messages`, not OpenAI `/v1/chat/completions`, so a protocol
shim is required; and it works through **tool calls**, so a model that never returns `tool_calls`
can chat but cannot use tools.

Check the foundation first:

```bash
sudo model-relay probe
```

- "supported ✔" -> the path is viable once the shim exists
- "no tool_calls returned" -> that model can only chat

`probe` picks the first model from `/v1/models`, sends one request with a tool, and looks for
`tool_calls` in the reply.

## One key per person

Each person gets an independent token with its own name, model allowlist and per-minute quota.
One person hitting the limit does not affect anyone else.

```bash
sudo model-relay token add tao company-gpt-pro 60   # name allowlist(-=all) rpm
sudo model-relay token add uncle claude-sonnet-4-5 30
sudo model-relay token list                          # name + fingerprint + models + rpm
sudo model-relay token show tao
sudo model-relay token rm tao                        # revoke now; next request is 401
```

- Token file: `/etc/model-relay/tokens`, `root:model-relay 640`, read-only for the service
- Logs only show a 6-char sha256 fingerprint; `ACCESS_LOG=off` records nothing at all
- `curl -H "Authorization: Bearer <token>" http://<addr>/whoami` only answers about yourself
- Revocation needs **no restart**: the file is re-read within 2s (`TOKENS_RELOAD_SEC`)
- The server stores no conversation content; a restart leaves nothing behind

## How rate limiting counts (RPM semantics)

One sentence: **RPM = external requests per token per minute, one ledger shared by both ports.**

| What you do | Counted |
| --- | --- |
| Ask 8080 directly | 1 |
| Ask 8081 (Chinese in) | 1 (the extra translation calls do not count) |
| Same token on 8080 then 8081 | 1 each, 2 total |
| Translate layer calling 8080 internally | 0 |

Internal calls are recognised via `/run/model-relay/internal.key` (0600, recreated at boot,
reused if present). Only the service user and root can read it; a client sending
`X-Relay-Internal` cannot fake it - the header is dropped and the quota is still charged
(there is a test for this).

## Security (defaults after the 1.2.x hardening)

**Authentication**

- **No valid token -> the service refuses to start** (exit code 2). There is no "no config means open" mode.
- **Unreadable token file -> also refuses to start.** A runtime read failure keeps the last good table and logs ERROR; it never degrades to "no auth".
- Requests without a token get 401; tokens are 48 hex chars and compared with `hmac.compare_digest`.
- Ports 8080 and 8081 share one token table, one rate limiter, one revocation path.
- One quota ledger, counted on 8080; the translation calls the layer makes for itself are free.
- The Windows client no longer skips certificate verification: system roots by default,
  full chain check with `-ca`, fingerprint pinning for self-signed (confirm once, error on change).

**Privacy**

- The server stores **no conversation content**.
- Logs contain `path model status bytes duration` only - **never the prompt**; tokens are a 6-char fingerprint.
- `/healthz` answers `{ok, version, role, auth}` and **never exposes the upstream URL**.
- Translation defaults to `upstream`; Google requires an explicit opt-in.
- The real upstream key lives only in `/etc/model-relay/relay.env` (600, root) and is never sent to Windows.

**Network**

- CORS is **off by default** (not a single CORS header). Set `CORS_ORIGIN=https://your-frontend` for browser clients; `*` opens it to everyone.
- Listen scope is yours to choose: `LISTEN_HOST=0.0.0.0` = LAN + Tailscale; `100.x.y.z` = Tailscale only.
- Only `/v1/*` is proxied, everything else 404; model allowlist violations are 403.
- Optional HTTPS: `sudo model-relay tls on` creates a self-signed cert (SAN includes hostname, LAN IP, Tailscale IP).
- Unknown transfer encodings are rejected explicitly: chunked request bodies get 411 instead of being silently dropped.
- The systemd units ship with hardening (`NoNewPrivileges`, `ProtectSystem=strict`, `RestrictNamespaces`, ...).

## HTTPS (optional, one command)

```bash
sudo model-relay tls on      # generate self-signed cert, update config, restart
sudo model-relay tls         # status
sudo model-relay tls off     # back to plain HTTP
```

Addresses become `https://192.168.x.x:8080/v1`:

- `modelrelay.exe` **accepts no certificate blindly**: the first time it prints the fingerprint,
  you compare it with `sudo model-relay cert` on Ubuntu, and only `y` saves it. Every later
  connection is compared against that fingerprint; a change (e.g. you re-ran `tls on`) is an error, not a silent reconnect.
- After a real certificate change, run `modelrelay trust` on Windows once.
- If you have a real cert (domain + CA), skip pinning: `modelrelay init -base https://... -ca your-ca.pem`
  verifies the full chain plus hostname, which is stronger than pinning.
- `curl --cacert <cert>`; browsers warn once and can be told to trust it.
- If you only use it inside the LAN, or you already run Tailscale (which encrypts anyway), you can skip HTTPS.

What self-signed + pinning does and does not do: it stops someone on the same LAN from reading
or rewriting traffic, and stops someone presenting a different certificate for that host
(fingerprint mismatch = disconnect). It is not a CA system - the first confirmation is still
on you.

### Reading the fingerprint

```bash
sudo model-relay cert        # SHA-256 fingerprint + covered addresses + validity
sudo model-relay tls         # status also shows it
```

The Windows side prints the same string; they must match before you continue.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| Windows cannot find the relay on the LAN | Different subnets, or AP/client isolation on the router (common on company WiFi). Type the address from `ip -4 addr` on Ubuntu manually. |
| `401 invalid token` | `sudo model-relay token list` and compare fingerprints; watch for stray spaces. |
| `502 cannot reach upstream` | On the Ubuntu box: `curl <upstream>/models` to verify the upstream itself. |
| `403 not in allowlist` | `sudo model-relay token list`, then `token rm` + re-add with the right models. |
| `429 rate limited` | That token hit its per-minute limit. Wait a minute, or re-add with a bigger number. |
| No idea which hop is broken | `sudo model-relay doctor` - five checks, the red one is the break. |
| Remote does not connect | `tailscale status` on both ends must be online; if UDP is blocked use `--derp-only`. |
| Replies arrive all at once | Something in the middle is buffering. The gateway sends `X-Accel-Buffering: no`; if you put nginx in front, set `proxy_buffering off` there too. |

## Build from source

```bash
./build.sh          # produces dist/modelrelay.exe and dist/model-relay_1.3.0_all.deb
```

Needs Go 1.23+ and `dpkg-deb`. Push a commit whose message contains `[release]` and GitHub
Actions publishes both files to Releases.

## No packages (plain Python)

```bash
UPSTREAM_BASE=http://10.0.0.9:8000/v1 \
UPSTREAM_KEY=sk-xxx \
CLIENT_TOKEN=$(openssl rand -hex 24) \
LISTEN_PORT=8080 \
python3 relay.py
```

`relay.py` has zero third-party dependencies; `relay.service` is the matching systemd unit and
`relay.env.example` is the config template.

## Tests

**64** behavioural tests, standard library only, nothing to install:

```bash
python3 -m unittest discover -s tests -v
```

Covered: refuse to start without tokens / with an unreadable file / with a malformed line;
401; per-token allowlist; per-token rate limits that do not interfere; token isolation
(`/whoami` only shows yourself); revocation takes effect within 2s on both ports; query strings
forwarded; chunked body -> 411; bad Content-Length -> 400; streaming chunk-by-chunk with
`finish_reason` and `usage`; CORS off by default; logs never contain prompt, token or upstream key;
HTTPS handshake; translate layer verifying the relay certificate.

Added in 1.2.2 (16 tests): Chinese system / developer / historical assistant / tool messages are
**not rewritten**, the current user message still translates, an English question is not
mistranslated because of Chinese history, multi-turn only touches user messages, images and
tool_calls are preserved; the internal key file is created 0600, a forged `X-Relay-Internal`
is still charged, a real internal call is not, one 8081 request counts once.

Added in 1.3.0 (15 Python + 8 Go tests): `MR_LANG=en|zh` switches every user-visible string
(logs, HTTP error messages, wizard prompts) and nothing else; responses keep the same fields and
status codes in both languages; unknown sentences are passed through untranslated; the Windows
client finally has Go tests (`tr`, `normalizePin`, `normBase`, `baseURL`, and the three TLS trust
modes including wrong-fingerprint and missing-certificate rejection).

Manual playground:

```bash
python3 tests/mock_upstream.py                                  # fake upstream (second terminal)
UPSTREAM_BASE=http://127.0.0.1:8000/v1 TOKENS_FILE=./tokens \
LISTEN_PORT=18090 python3 relay.py
```

`tokens` is one line per token: `name token allowlist(-=all) rpm`.

## Files

```
relay.py                    gateway (single file, zero dependencies)
translate.py                translate layer (8081, zero dependencies)
packaging/debian/           deb packaging (control / maintainer scripts / admin command)
client/                     Windows client (Go: wizard + discovery + self-checks)
client/main_test.go         Go tests for the client
build.sh                    one-shot build of both packages
.github/workflows/release.yml   [release] commit publishes Releases
tests/                      behavioural tests (stdlib unittest)
tests/test_i18n.py          language-switch tests
SECURITY.md                 threat model, boundaries, known risks
SECURITY.en.md              English version of the above
TRANSPARENCY.md             plain-language transparency notes (Chinese)
docs/                       audit reports, data flow, network behaviour
sbom/bom.json               CycloneDX SBOM (zero runtime dependencies)
```

## Version history

- 1.3.0 - bilingual UI (`MR_LANG`, English by default), Go client tests, English docs
- 1.2.2 - client certificate pinning, translate only `role=user`, single RPM ledger
- 1.2.1 - auth hardening, privacy defaults, request-boundary fixes, tests
- 1.2.0 / 1.1.0 / 1.0.0 - earlier releases

No security guarantee is implied. See `SECURITY.md` for what this project explicitly does **not** promise.
