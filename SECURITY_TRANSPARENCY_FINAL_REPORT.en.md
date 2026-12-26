# model-relay: security transparency and system impact - final audit report

Chinese original: `SECURITY_TRANSPARENCY_FINAL_REPORT.md` (21 KB, line-level detail). This English edition
carries the same 20 sections and conclusions; where a number exists it is the same number.

## 1. Project and audited version

- Repository: https://github.com/TaoByteDev/model-relay (public, `main`)
- Audited: 1.2.2 (`28c69f0`), addendum for 1.3.0 (bilingual UI)
- Date: 2026-12-26, environment: Linux cloud VM, Python 3.12.11 / Go 1.23.0, non-root, no systemd, no internet
- Author of this report: the maintainer. **Self-review, not third-party audit.**

## 2. Scope

In: `relay.py`, `translate.py`, `client/main.go`, `packaging/debian/*`, `build.sh`, `release.yml`, `tests/`, docs.
Out: the upstream model service, the company network, Tailscale itself, real Actions runs, old release binaries.

## 3. Complete behaviour inventory

The project has exactly four software behaviours a user can trigger:

1. a gateway on 8080 that checks a token, applies an allowlist and a per-minute quota, and forwards OpenAI-compatible requests;
2. an optional translate layer on 8081 that translates only `role=user` text;
3. a Windows wizard that pairs a machine and runs four self-checks;
4. admin commands (`setup`, `doctor`, `test`, `probe`, `token *`, `tls *`, `translate *`, `off`, `logs`, `url`, `cert`).

No daemon on Windows, no scheduled task, no browser extension, no kernel driver.

## 4. Filesystem access inventory

Debian side: reads `/etc/model-relay/relay.env` (600), `/etc/model-relay/tokens` (640), reads/writes
`/run/model-relay/internal.key` (600), reads `tls/` if HTTPS is on, writes journald. Does not read home
directories (`ProtectHome`) or `/root`.

Windows side: reads/writes `%AppData%\model-relay\config.json` (user), reads the `-ca` file you name.
Does not read browser profiles, messaging apps or SSH keys.

## 5. System modification inventory

| Item | Windows | Ubuntu |
| --- | --- | --- |
| user/group created | no | `model-relay` (nologin, no home) |
| files under /opt, /usr/bin | no | yes |
| config under /etc | no | yes (600 / 640) |
| systemd units | no | two units, `enable`d at install (boot start); a fresh install is not started until `setup` |
| environment variables | three user-scope `OPENAI_*` (`-noenv` to skip) | no |
| firewall / DNS / routes | not touched | not touched |
| startup entries | none | systemd `enable` only |
| scheduled tasks, drivers, services on Windows | none | - |

## 6. Network connection inventory

Server: listen 8080 (and 8081 if enabled); outbound only to `UPSTREAM_BASE`; outbound to
`translate.googleapis.com` **only** with `TRANS_BACKEND=google`; `doctor` may reach tailscale.com when
**you** run it.
Client: LAN `/healthz` scan on wizard start (254 addresses per interface), then four requests to the
configured relay; one TLS handshake to fetch the fingerprint on first trust.
No telemetry, no crash reporting, no auto-update.

## 7. User data flow

User text -> (8081 translate, optional) -> 8080 relay -> upstream model. Only `role=user` text is
translated; system / developer / assistant / tool messages pass untouched. The server persists no
conversation content. Logs contain path, model name, status, bytes, duration and a 6-char token
fingerprint - never the prompt.

## 8. Third-party services

| Service | When | What is sent |
| --- | --- | --- |
| `translate.googleapis.com` | only if `TRANS_BACKEND=google` | the sentences being translated (in the URL) |
| `tailscale.com` | only when you run `doctor` | nothing about your prompts |
| GitHub | only when the maintainer cuts a release | build artifacts |

Nothing else. No analytics, no CDN, no ad network.

## 9. Permissions and isolation

Service runs as `model-relay` (nologin) with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`,
`PrivateTmp`, `PrivateDevices`, only `/run/model-relay` writable. Tokens 640 root:model-relay so the
service can read and only root can write. Windows side uses user-scope variables only, never machine scope,
no admin.

## 10. Dependencies and supply chain

Zero third-party runtime dependencies: Python standard library only, Go standard library only,
`sbom/bom.json` with `components: []`. deb depends on `python3 (>= 3.8)`, `adduser`, `passwd`.
The deb is unsigned and the exe has no code signature (F-14); trust is a SHA-256 table.

## 11. Vulnerability inventory

15 findings, no P0/P1: F-01 P2 (pin mode ignores validity), F-02 P3, F-03 P3, F-04 P2 (wizard scans /24),
F-05 P3 (TOFU), F-06 P3 (`/healthz` version), F-07 P3 (header passthrough), F-08 P3 (no Host check),
F-09 P3 (Google text in URL), F-10 P3 (translation fail-open), F-11 P4 (internal key group-readable),
F-12 P2 (no client tests), F-13 P3 (no uninstall command), F-14 P4 (unsigned deb), F-15 P4 (path not
normalised). Line numbers in `docs/SECURITY_AUDIT_REPORT.md`.

## 12. Fixed in the first two rounds (with tests)

- Authentication: refuse to start without a valid token; unreadable token file also refuses; 8080 and 8081 share one token table; no silent degradation.
- Privacy: default backend `upstream`; Google explicit; `/healthz` no longer exposes `UPSTREAM_BASE`; log review.
- Network: CORS off by default; optional HTTPS; no admin data without auth.
- Request forwarding: query string preserved; chunked/unknown transfer encodings rejected (411); body limits on both services; SSE streaming kept; upstream metadata retained.
- Release engineering: versions unified in four places; `release.yml` no longer pins v1.2.0; automated tests added.
- 1.2.2: client certificate pinning (no unconditional `InsecureSkipVerify`), translate only `role=user`, single RPM ledger.
- 1.3.0: bilingual UI (`MR_LANG`), 15 i18n tests, 8 Go client tests (F-12 partially closed), English docs.

## 13. Not fixed (15 findings)

Still open unless listed in section 12. F-01 and F-04 are the two that matter most; both need a decision
because fixing them changes client behaviour (expiry rejection, scan opt-out).

## 14. Test results

- `py_compile`: clean
- `unittest`: **64 tests OK** (10.7s English, 10.6s with `MR_LANG=zh`)
- `go vet`: clean; `go test`: **8 PASS**
- `GOOS=windows go build`: success, 5,830,144 bytes
- `bash build.sh`: deb 26,492 bytes, version check passed
- manual three-process chain: rewriting, log hygiene, 0600 internal key - all verified

Unverified: Windows runtime, real `dpkg -i`, real systemd, packet capture, Google backend, real Actions.

## 15. Install and uninstall verification

Install/uninstall verified by reading `postinst`/`prerm`/`postrm` plus `dpkg-deb` layout - **not** by a real
`dpkg -i` round trip (no root, no systemd). Windows uninstall is three documented manual steps (F-13).

## 16. Residual risk

1. root on the relay box sees everything (out of scope).
2. The company sees every prompt (inherent).
3. First trust is TOFU. 4. Quotas are in-memory. 5. The wizard's 254 probes really go out.
6. Unsigned artifacts. 7. Expired certificates still accepted in pin mode (F-01).

## 17. What cannot be verified here

Windows real-machine behaviour; real systemd sandboxing; real package manager round trip; packet capture;
Google backend; real GitHub Actions execution; `setx` registry landing.

## 18. What this means for a normal user

Install the deb, run `setup`, double-click the exe, paste two lines into your client. One token per person,
revocation without restart, prompts not logged, translation staying inside the intranet by default.
What it does not do: protect you from the box owner, from the company, or from your own first-time
fingerprint confirmation.

## 19. Required before any release

1. Decide on F-01 and F-04. 2. Re-run the full suite in both languages. 3. Recompute artifact SHA-256 and
publish them in the release notes. 4. Explicit human approval - nothing is released automatically.

## 20. Final conclusions

**Conclusion 1 - source audit:** no P0/P1. Auth, token isolation, RPM semantics, message-role boundary and
request-boundary handling are covered by tests and were executed for real. 15 P2/P3/P4 remain.

**Conclusion 2 - runtime behaviour:** Linux-side behaviour was measured (listening, files, logs, live
three-process chain, message rewriting). Windows and systemd sides are **not verified** and are not claimed
to be.

**Conclusion 3 - release artifact trust:** artifacts are built from the audited tree, version-checked and
SHA-256 recorded, but **unsigned**. "No high-severity issue found" is not a security guarantee, and this
project offers no "audited secure" claim of any kind.
