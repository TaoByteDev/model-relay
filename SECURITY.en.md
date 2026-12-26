# Security Policy

Applies to version 1.3.0. The Chinese original is `SECURITY.md`; the item-by-item hardening logs of
1.2.1 / 1.2.2 live in commit `28c69f0` (`git show 28c69f0:SECURITY.md`).

If you want evidence rather than conclusions: `docs/SECURITY_AUDIT_REPORT.md` (20 checks + 15 findings),
`docs/TEST_EVIDENCE.md` (real commands and output), `docs/NETWORK_BEHAVIOR.md` (what packets leave the box),
`docs/SYSTEM_IMPACT.md` (what is installed, what is removed), `docs/DATA_FLOW.md` (where the prompt goes).

---

## 1. Security goals

In priority order:

1. **Only someone with a valid token can use the model.** Without one, relay.py refuses to start at all; apart from `/healthz`, every path returns 401.
2. **The upstream URL and API key never leave the Ubuntu box.** They live in `relay.env` (600, root) and process memory; no response ever contains them.
3. **One token going bad does not affect the others.** Allowlist, per-minute quota and revocation are per token.
4. **User text does not leave the intranet by default.** Translation defaults to the intranet upstream; Google must be switched on explicitly, and the README says what that means before you do it.
5. **You can audit it and revoke it.** Logs show who, when, how much, success or not - but not what was asked. Remove one line from the token file and the next request is rejected.
6. **No pretending.** Every guarantee below maps to a line of code or a test output. What cannot be done is in section 5.

## 2. Threat model

### Assets

| Asset | Where it lives | Impact if lost |
| --- | --- | --- |
| Upstream API key | `/etc/model-relay/relay.env` on Ubuntu | Free use of company quota, traceable back to the owner |
| Token file | `/etc/model-relay/tokens` | Someone else can spend your quota under your name |
| User prompt | Memory + the upstream service | The company can see what you asked |
| Upstream URL | `relay.env`; `/healthz` never returns it | Internal network topology leaks |

### Adversaries considered

| Adversary | Capability | What this project does | Residual risk |
| --- | --- | --- | --- |
| A. Unknown device on the same LAN | Can send packets, has no token | Everything except `/healthz` needs a Bearer token; 48-hex tokens; RPM limits; failures count too | `/healthz` is discoverable (F-06) |
| B. Someone holding one valid token | One legitimate token | Token -> model allowlist; token -> own RPM bucket; `/whoami` answers only about yourself | Several people sharing one token cannot be told apart |
| C. Man in the middle (same WiFi, hijacked router) | Can read and rewrite traffic | HTTPS with fingerprint pinning; a changed fingerprint is an error | First trust is TOFU (F-05); plain HTTP mode has no protection |
| D. Non-root user logged into the Ubuntu box | Can read processes and files | tokens 640 root:model-relay; relay.env 600; service user is nologin | Same-group users can read the token file (F-11) |
| E. **root on the box (e.g. the uncle)** | Everything | **Not defended.** root can read, change and replay anything | Out of scope, see section 3 |

## 3. Boundaries (what this project explicitly does not do)

1. **It does not defend against server root.** The box owner is the admin: they can read `relay.env`, read tokens, sniff traffic, edit code. This project can only ensure they do not get these *through a vulnerability here* - it cannot ensure they cannot get them at all.
2. **It cannot keep prompts away from the company.** Requests end at a company model service, entirely outside this project's control.
3. **No user management.** No signup, no passwords, no self-service tokens. Adding a person = adding a line to `tokens`.
4. **No content filtering.** It does not block, rewrite or record prompt content.
5. **No multi-tenant isolation.** All tokens run inside one Python process; isolation is at the variable level, not container or sandbox level. One token's request cannot read another's data, but same-process memory exposure is not zero.
6. **No DDoS resistance.** Only a concurrency cap (`MAX_CONCURRENT=8`) and RPM.
7. **No local encryption.** Both configs are plain text protected by file permissions.
8. **No binary signatures.** The deb has no GPG signature and the exe has no code signature (F-14); trust is a SHA-256 table.
9. **No "audited secure" claim.** The audit in `docs/` is self-review (section 6 of the report).
10. **Tailscale itself is out of scope.** How it encrypts and routes is its own business.

## 4. Permissions

### Ubuntu (after installing the deb)

| Object | Mode | Notes |
| --- | --- | --- |
| service user `model-relay` | nologin, home `/nonexistent`, no sudo, no extra groups | both units run as it |
| `/etc/model-relay/relay.env` | 600 root:root | upstream URL + API key |
| `/etc/model-relay/tokens` | 640 root:model-relay | read-only for the service, only root writes |
| `/run/model-relay/internal.key` | 600 model-relay | internal credential for 8081 -> 8080, reused if present |
| unit hardening | `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices` | only `/run/model-relay` is writable |
| admin command | `model-relay {status,test,probe,doctor,lan_ip,tls,google,translate,token,setup,url,cert,logs,off}` | needs sudo |

Installing runs `systemctl enable model-relay` (so it starts at boot) but a **fresh** install does
not start it immediately; `postinst` only restarts when a real token already exists. `setup` brings
it up once configured.

### Windows (client)

| Object | Mode | Notes |
| --- | --- | --- |
| `%AppData%\model-relay\config.json` | 0600 for the current user | base / token / model / fingerprint |
| `OPENAI_*` user environment variables | current user only | user scope via `setx`, never machine scope, no admin needed |

## 5. Known risks (not hidden)

All 15 findings with line numbers are in `docs/SECURITY_AUDIT_REPORT.md` section 4. The ones that matter:

1. **Pinning does not check certificate validity dates (F-01).** A certificate whose fingerprint matches is still accepted after it expires. An attacker cannot forge a matching fingerprint, but "expired and still connected" is wrong.
2. **First trust is TOFU (F-05).** If the very first connection happens on a hostile network, the wrong fingerprint gets stored. Do the first pairing on the same LAN as the relay.
3. **The wizard scans the LAN (F-04).** Double-clicking sends 254 requests to the local /24. Use `modelrelay init` if you do not want that.
4. **Google translation puts text in the URL (F-09).** Off by default; turning it on means a third party sees what you asked it to translate, including path logs.
5. **Translation failures fail open.** If translation fails, the Chinese goes upstream unchanged (F-10), with a warning only.
6. **`/healthz` is unauthenticated and reports the version (F-06).** Useful for monitoring, price is fingerprintability.
7. **The client had no automated tests until 1.3.0 (F-12).** As of 1.3.0 there are 8 Go tests covering the language layer, pin normalisation, base normalisation and the three TLS trust modes.

## 6. Reporting a vulnerability

1. Open an issue at https://github.com/TaoByteDev/model-relay/issues titled `security:` with version
   (the `version` in `/healthz`), reproduction steps and impact.
2. If the details should not be public (e.g. an auth bypass), describe the class of issue and the impact first,
   without exploit code, and a private channel will be arranged in the issue. There is **no dedicated security
   email and no PGP key** - not inventing one.
3. Never paste real tokens, real upstream keys or real company hostnames. Reproduce with the local mock.
4. No NDA, no bounty, and you will not be banned for reporting.

## 7. Update policy

- The version lives in three places (`packaging/debian/control`, `VERSION` in `relay.py` / `translate.py`,
  `const version` in `client/main.go`). `build.sh` refuses to package if they differ.
- Releases are triggered by a commit containing `[release]`. **Nothing is released automatically**; a human
  looks at the test output first.
- Before any release: `py_compile` clean, `unittest` green, `go vet` clean, `GOOS=windows go build` succeeds.
  "Not run" is never written as "passed" (see the unverified table in `docs/TEST_EVIDENCE.md`).
- No timelines, no backports, no LTS. Only `main` is maintained.
- Security fixes change code, add a regression test and update the matching section here.

## 8. What this project does **not** offer

Terms other projects like to print, which this one does not claim:

- No third-party security audit, no penetration test report, no CVE.
- No SOC 2 / ISO 27001 / any compliance certification.
- No FIPS 140 module, no national crypto algorithms.
- No end-to-end encryption. Transport can be TLS 1.2+ (self-signed or CA); storage is always plain text.
- No zero trust, no mTLS (clients hold no certificate), no RBAC (only "allowlist + RPM").
- No intrusion detection, no signed audit log, no tamper-proof logging (logs go to journald / stdout).
- No wording such as "absolutely secure" or "unbreakable". P0/P1 findings would be stated plainly and fixed first.
