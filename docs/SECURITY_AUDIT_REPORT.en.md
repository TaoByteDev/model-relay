# Security audit report (v1.2.2 code, 1.3.0 addendum)

- Target: `TaoByteDev/model-relay`, main branch, version 1.2.2 at audit time
- Audited HEAD: `28c69f0` (code from `631f726` relay.py, `45fe194` client/main.go, `659d202` translate.py, `4f85c5e` / `881e5d3` new tests, `ca69bf4` admin command; later commits were docs only)
- Audit date: 2026-12-26
- Tools: python3, unittest, py_compile, go vet, go build, openssl, dpkg-deb, ss, curl, grep (no static analyser, no fuzzer)
- Auditor: the project maintainer (**self-review, not a third-party audit**)
- Environment: Linux cloud VM, Python 3.12.11 / Go 1.23.0, non-root, no systemd, no outbound internet
- **Addendum:** main is now 1.3.0 (bilingual UI). The findings table below is unchanged except F-12, partially
  closed by `client/main_test.go` (8 Go tests). Test counts moved from 49 to 64 Python tests; nothing in the
  audit conclusions changed.

## 1. Scope

| In scope | Out of scope |
| --- | --- |
| `relay.py` (gateway, 731 lines) | the upstream model service itself |
| `translate.py` (translate layer, 709 lines) | the company intranet environment |
| `client/main.go` (Windows client, 824 lines) | Tailscale itself |
| `packaging/debian/*` (control, postinst/prerm/postrm, both units, admin command) | real GitHub Actions execution |
| `build.sh`, `.github/workflows/release.yml` | previously released binaries |
| all of `tests/` | - |
| docs and config defaults | - |

## 2. Method

1. Read every source file above in full (not inferred from reports).
2. Ran real commands: `py_compile`, `unittest` (64), `go vet`, `GOOS=windows go build`, `bash build.sh`, `dpkg-deb` structure check, secret scan.
3. Started three real processes (mock upstream + relay + translate) and observed behaviour, listen addresses, files written, log content, the body the upstream actually received.
4. Re-ran the same suite on a fresh clone to prove "the code in the repo" passes.
5. Not done: Windows hardware, packet capture, real systemd, real `dpkg -i`. Reasons in section 6.

## 3. Check-by-check results

Status: `VERIFIED` = code read + actually executed; `CODE_REVIEWED` = code read only; `PARTIALLY_VERIFIED`.

| # | Check | Method | Result | Status |
| --- | --- | --- | --- | --- |
| 1 | Authentication / authorisation | code + tests | refuses to start without tokens; everything but `/healthz` is 401; multi-token isolation; `/whoami` only about yourself | `VERIFIED` |
| 2 | Token storage and log redaction | code + live run | tokens 640 root:model-relay; logs show a 6-char fingerprint only; no prompt | `VERIFIED` |
| 3 | HTTPS certificate verification (client) | code + real cert | three modes: CA full chain / fingerprint pin / system roots; unconditional skip removed | `VERIFIED` (self-signed + mismatch); validity dates missing, see F-01 |
| 4 | TLS configuration | code | server min TLS 1.2; client `MinVersion: TLS1.2` | `CODE_REVIEWED` |
| 5 | Upstream address validation | code | upstream comes only from `relay.env`, never from a request; no SSRF to arbitrary hosts | `CODE_REVIEWED` |
| 6 | SSRF | code | as above; request path may contain unnormalised `..` (F-15) | `CODE_REVIEWED` |
| 7 | DNS rebinding | code | no Host header validation (F-08); mitigated by Bearer token + CORS off | `CODE_REVIEWED` |
| 8 | Request boundary / smuggling | code + tests | unsupported `Transfer-Encoding` -> 411; bad CL -> 400; oversized -> 413; short body -> 400 (`relay.py:506-558`) | `VERIFIED` |
| 9 | Header forwarding | code | `STRIP_REQUEST` drops hop-by-hop/host/authorization/x-api-key/content-length/accept-encoding (`relay.py:93-94`); the rest (incl. Cookie) passes through (F-07) | `VERIFIED` (partial) |
| 10 | Body size limits | code + tests | relay 32MB (`relay.py:76`), translate 32MB (`translate.py:63`), configurable; fails fast before reading | `VERIFIED` |
| 11 | SSE streaming | code + live run | `read1()` chunk-by-chunk, chunked, `no-cache`, `X-Accel-Buffering:no`; translate layer re-emits finish_reason/usage | `VERIFIED` |
| 12 | Error handling | code | upstream unreachable -> 502; queue full -> 429; client disconnect does not dump a stack | `CODE_REVIEWED` |
| 13 | Concurrency / resource exhaustion | code | `MAX_CONCURRENT=8` (`relay.py:97`), queue timeout; `LimitNOFILE=8192`; threaded server with a cap | `CODE_REVIEWED` |
| 14 | RPM semantics | code + tests | one ledger on the relay; internal translation free; forged header still charged | `VERIFIED` |
| 15 | Message role handling | code + live run | only `role=user` is translated; system/developer/assistant/tool untouched | `VERIFIED` |
| 16 | Translation privacy boundary | code | default `upstream` (stays in the intranet); `google` requires opt-in (F-09) | `CODE_REVIEWED` |
| 17 | File permissions | live run + code | relay.env 600, tokens 640, internal.key 600, Windows config.json 600 | `VERIFIED` (Linux side) |
| 18 | Secret leakage | scan + live run | no real key in the repo; the README sample token is easily mistaken for one (F-02); `/healthz` reports the version (F-06) | `VERIFIED` |
| 19 | Dependencies / supply chain | code | Python stdlib only; Go stdlib only; empty `require` | `VERIFIED` |
| 20 | Install / upgrade / uninstall scripts | code + package layout | postinst creates the service user and `systemctl enable`s the unit (boot start), but does not start a fresh install; purge removes config; deb unsigned (F-14) | `PARTIALLY_VERIFIED` |

## 4. Findings

Severity: P0 blocker / P1 high / P2 medium / P3 low / P4 info. **No P0 or P1 in this round.** All line numbers re-checked with grep.

| ID | Severity | Issue | Location | Status |
| --- | --- | --- | --- | --- |
| F-01 | P2 | Pin mode does **not** check certificate validity or hostname (`InsecureSkipVerify: true` + SHA-256 compare only). An expired certificate still connects | `client/main.go:103-118` | open |
| F-02 | P3 | The sample token in the README is 48 hex chars and looks like a real one | `README.md:46,75` | open |
| F-03 | P3 | `relay.env` comment says "regenerated on restart, not persisted"; implementation reuses if present | `packaging/debian/relay.env:9` | open (README/SECURITY corrected) |
| F-04 | P2 | The Windows wizard scans its whole /24 on start (254 requests per interface, 128 concurrent, no switch) | `client/main.go:300-343`, `:715` | open (documented) |
| F-05 | P3 | `fetchCert()` skips verification to get the fingerprint; first trust is TOFU | `client/main.go:136-157` | open (design trade-off, documented) |
| F-06 | P3 | `/healthz` is unauthenticated and reports the exact version | `relay.py:428-433`, `translate.py:378-381` | open (intentional) |
| F-07 | P3 | relay forwards every non-blacklisted client header (incl. Cookie, Referer) | `relay.py:571-580` | open |
| F-08 | P3 | neither service validates `Host`; no DNS-rebinding defence | `relay.py`, `translate.py` | open |
| F-09 | P3 | `google` backend puts the text in the URL query string, which lands in third-party access logs | `translate.py:170-174` | open |
| F-10 | P3 | translation failure is fail-open: the Chinese goes upstream unchanged with a WARN | `translate.py:233-236` | open (deliberate) |
| F-11 | P4 | `internal.key` is readable by the `model-relay` group; a same-group process could fake an internal call | `relay.py:70`, `:260-289`, `:370-373` | documented |
| F-12 | P2 | **Windows client had zero automated tests** (`[no test files]`) | `client/` | **partially closed in 1.3.0** (8 Go tests; F-01 still uncovered) |
| F-13 | P3 | no `uninstall` subcommand; three manual steps | `client/main.go` | open (steps documented) |
| F-14 | P4 | deb not GPG-signed; no signing key published | `build.sh` / CI | open |
| F-15 | P4 | forwarding path not normalised (`..`, `//` passed to the upstream) | `relay.py:562-569` | open |

### Why no code was changed in that round

The rule given was "audit first, then plan; show major issues before touching code". There was no P0/P1,
and any of the 15 changes would alter the recorded artifact SHA-256 and version numbers before a human
had reviewed anything. So the fixes were written down and left for a decision instead.

### Recommended order (awaiting approval)

1. **F-01** (P2, ~10 lines): add `now.Before(NotBefore)||now.After(NotAfter)` to `VerifyConnection`; tell the user to re-run `tls on`. The real security gap.
2. **F-12** (P2): add `main_test.go` covering `normalizePin` / `tlsFor` / `normBase` / `baseURL`. **Done in 1.3.0.**
3. **F-04** (P2): `-noscan` switch or ask before scanning; drop concurrency to 32.
4. **F-03** (P3, one comment): "recreated at boot, reused if present".
5. **F-02** (P3): README sample becomes `<48-hex-token>` placeholder.
6. Optional P3/P4: Host allowlist, google via POST body, path normalisation, deb signing.

## 5. Reproduction

**F-01 (pin ignores expiry)**

1. `openssl req -x509 -days 0 ...` for an already-expired self-signed cert.
2. Point `TLS_CERT`/`TLS_KEY` at it and start the relay.
3. `modelrelay init -base https://127.0.0.1:18443 -token ...`, confirm the fingerprint, save.
4. `modelrelay check` -> expected to fail, **actually connects** as long as the fingerprint matches.

**F-04 (scan fan-out)**

1. In an isolated VM: `tcpdump -ni any 'tcp[tcpflags] & tcp-syn != 0 and port 8080'`.
2. Double-click `modelrelay.exe`.
3. 254 SYNs to the local /24.

**F-12 (no client tests) - before 1.3.0**

```bash
cd client && go test ./...
# ?   modelrelay  [no test files]
```

## 6. Limitations of this audit

1. **No Windows machine or VM.** Every claim about environment variables and uninstall leftovers is code review plus general Windows behaviour, not measurement. Marked `CODE_REVIEWED` / `NOT_VERIFIED`.
2. **No root, no packet capture.** The network list comes from call sites plus locally started services (`ss`); no system-wide traffic monitoring.
3. **No systemd.** The unit sandbox options were not exercised for real.
4. **No outbound internet.** The real behaviour of the `google` backend was not verified; only the config branch and fields.
5. **No real `dpkg -i`.** Install/uninstall read from postinst/prerm/postrm plus `dpkg-deb` layout.
6. **Self-review.** Not a third-party audit; no certification of any kind.

## 7. Conclusion (two layers)

- **Source audit:** no P0/P1. Authentication, token isolation, RPM semantics, message-role boundary and
  request-boundary handling all have tests and were executed for real. 15 P2/P3/P4 findings remain;
  F-01, F-04 and F-12 were the recommended next three (F-12 done in 1.3.0).
- **Runtime verification:** Linux-side behaviour was measured (listening, files, logs, live chain, rewriting).
  Windows and systemd sides are **not verified** and are not claimed to be.

-> "No high-severity issue found" is not "secure". This project offers no "audited secure" guarantee.
