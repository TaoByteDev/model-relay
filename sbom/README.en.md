# SBOM (software bill of materials)

Chinese original: `sbom/README.md`.

## Files

- `sbom/bom.json` - CycloneDX 1.5 document describing the project's own metadata and its components.

## The actual situation

`components` is an **empty array**. That is accurate, not an omission:

- **Python side**: `relay.py` and `translate.py` import only the standard library (`http.server`,
  `socketserver`, `json`, `threading`, `hmac`, `ssl`, `urllib`, `re`, `os`, `sys`, `time`). No `pip install`.
- **Go side**: `client/main.go` uses only the standard library (`net/http`, `crypto/tls`, `crypto/x509`,
  `encoding/json`, `os`, `fmt`, `time`, `net`, ...). `go.mod` has no `require` entries.
- **deb runtime dependencies**: `python3 (>= 3.8)`, `adduser`, `passwd` - distribution packages, not bundled code.

So there is nothing to list as an embedded third-party component.

## How to check it yourself

```bash
# Go side: no external modules
go list -m all            # expect only the main module

# Python side: no third-party imports
grep -hE "^(import|from) " relay.py translate.py | sort -u

# deb dependencies
dpkg-deb -f dist/model-relay_1.3.0_all.deb Depends
```

## What it does not contain

- No transitive tree, because there is none.
- No hashes of the deb/exe. Artifact hashes live in `docs/TEST_EVIDENCE.md`; they are local build
  hashes, not signatures.
- No licence inventory: the project is MIT; stdlib code is covered by the language runtimes' licences.

## How to update

Whenever a dependency is added (which would break the zero-dependency goal), regenerate
`bom.json` (`components` filled in, `bom-ref`, version, licence) and update this page. Current
status: still zero.
