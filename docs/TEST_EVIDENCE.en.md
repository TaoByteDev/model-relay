# Test evidence (TEST_EVIDENCE)

Chinese original: `docs/TEST_EVIDENCE.md` (recorded against 1.2.2). This English edition records the
1.3.0 rerun. Every command below was actually executed; output is copied, long output truncated.
Items not run are listed separately at the end.

## Environment

```
$ python3 -V
Python 3.12.11
$ go version
go version go1.23.0 linux/amd64
$ id -u
1000        # non-root
```

The build/test machine is a Linux cloud VM: **no Windows, no systemd, no root, no outbound internet.**
That decides which items can only be statically reviewed.

## 1. Python compile check

```
$ python3 -m py_compile relay.py translate.py tests/*.py
(no output, exit 0)
```
`VERIFIED`

## 2. Behaviour tests (64)

```
$ python3 -m unittest discover -s tests
Ran 64 tests in 10.7s
OK

$ MR_LANG=zh python3 -m unittest discover -s tests
Ran 64 tests in 10.6s
OK
```
`VERIFIED` in both languages. Groups: auth/refuse-to-start 4, isolation 1, allowlist 2, rate limit 2,
revocation 2, query string 2, transfer encoding 4, streaming 2, CORS 1, log hygiene 2, translation both
ways 2, body limits 1, HTTPS 3, shared quota 1, message roles 10, internal quota 6, i18n 15.

The original 49-test run (1.2.2) is kept in the Chinese edition; nothing was deleted to make the count
grow - the 15 new tests are `tests/test_i18n.py`.

## 3. Real multi-process chain (three processes on this box)

Ports: mock upstream 19101, relay 19102, translate 19103. Token self-made, rpm=0 (unlimited).
`INTERNAL_KEY_FILE` pointed at a temp dir (`/run` is not writable as non-root).

```
$ ss -ltnp | grep 19102
LISTEN 0  5  0.0.0.0:19102  0.0.0.0:*  users:(("python3",pid=…,fd=5))
$ curl -s http://127.0.0.1:19102/healthz
{"ok": true, "version": "1.3.0", "role": "relay", "auth": "required"}
$ ls -l $TMP/internal.key
-rw------- 1 user user 65 … internal.key
```

-> listen address, minimal healthz fields, 0600 internal key: `VERIFIED`.

Sending one Chinese system + Chinese user message to the translate port and reading what the upstream got:

```
upload entry 1: /v1/chat/completions  {"messages":[{"role":"system","content":"You are a transl…"}]}   <- internal translate call
upload entry 2: /v1/chat/completions  {"messages":[
                 {"role":"system","content":"你是审核助手"},      <- unchanged
                 {"role":"user","content":"Hello world."}]}    <- translated
```

Three `VERIFIED` conclusions: the layer really does one internal translation call with the same model;
**system messages are not rewritten**; **only the user message becomes English**.

## 4. Log hygiene

```
INFO  relay 1.3.0 listening 0.0.0.0:19102 (http) access log=on
INFO  GET /v1/models model=- status=200 161B 1ms tok=78b3a0
```

-> with access logging on there is still only path/status/bytes/duration/6-char fingerprint:
no token, no prompt. `VERIFIED`

## 5. Go client

```
$ go vet ./...
(no output, exit 0)
$ go test ./...
PASS  8 tests
$ GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" .
(success)  5830144 bytes
```

`go test` was `NOT_APPLICABLE` in 1.2.2 (no test files). In 1.3.0 there are 8 Go tests covering
`tr` / `trArgs`, `normalizePin`, `fmtPin`, `normBase`, `baseURL`, `isHTTPS` and the three `tlsFor`
branches (HTTP -> nil; missing CA file -> error, no downgrade; pin mode -> wrong fingerprint rejected,
correct one accepted, no peer certificate rejected; system-roots mode -> `InsecureSkipVerify == false`).

## 6. Packaging and artifacts

```
$ bash build.sh
dist/modelrelay.exe  5,830,144 B
 dist/model-relay_1.3.0_all.deb  26,492 B

$ sha256sum dist/*
9091ef6723b68ad54d19d7e8af14dc955f05ba36f11540d78a84dc7e4a2197cd  modelrelay.exe
ee89353e07ed511382ddb378057d62024bb6552955213b661e136081d64d9b32  model-relay_1.3.0_all.deb
```

These hashes are **local build artifacts**, not published files (no Release was cut for 1.3.0) and not signatures.

```
$ dpkg-deb -f dist/model-relay_1.3.0_all.deb Package Version Architecture Depends
Package: model-relay
Version: 1.3.0
Architecture: all
Depends: python3 (>= 3.8), adduser, passwd
```

Package permissions match `build.sh` (postinst/prerm/postrm 755, relay.env 600). `VERIFIED`

## 7. Secret scan

```
$ grep -rInE "sk-[A-Za-z0-9]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|[0-9a-f]{48}" \
    --include="*.py" --include="*.go" --include="*.sh" --include="*.yml" \
    --include="*.md" --include="relay.env*" .
./README.md:46:  7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
./README.md:75:API Key  : 7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
```

-> only two hits, both **sample output** in the README; no file references those strings and all test
tokens are self-made (`TAAA…/TQ11…/TAUDIT…`). No real key, no private key. It still looks like a real
token, which is finding F-02. `VERIFIED`

## 8. Not verified on this machine (not hidden)

| Item | Why not | Consequence |
| --- | --- | --- |
| Full Windows clean-VM run (install/run/uninstall/registry/capture) | Linux VM only | the Windows rows in `SYSTEM_IMPACT` are `CODE_REVIEWED` |
| real `dpkg -i` / `apt purge` round trip | non-root, no systemd | install scripts read only + package layout check |
| systemd units actually running | same | `ProtectSystem` etc. not exercised |
| packet capture (tcpdump/Wireshark) | needs root + two real subnets | network list from code + local runs |
| 254-address LAN fan-out | cloud VM, scanning production subnets is not appropriate | `scan()` is code review only |
| `google` translation for real | no outbound internet | only the config branch was verified |
| real GitHub Actions run | cannot execute locally | workflow statically reviewed |
| `setx` registry landing on Windows | no Windows | written as `NOT_VERIFIED` |

## 9. Reproduce

```bash
git clone https://github.com/TaoByteDev/model-relay && cd model-relay
python3 -m py_compile relay.py translate.py tests/*.py
python3 -m unittest discover -s tests -v
MR_LANG=zh python3 -m unittest discover -s tests   # Chinese UI pass
cd client && go vet ./... && go test ./... && cd ..
bash build.sh && sha256sum dist/*
```
