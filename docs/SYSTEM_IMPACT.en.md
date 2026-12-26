# System impact (SYSTEM_IMPACT)

Chinese original: `docs/SYSTEM_IMPACT.md`. What changes on the two machines, and how to undo it.

## 1. Windows client (modelrelay.exe, single file, no installer)

### 1.1 on install

Nothing. There is no installer, no registry service, no startup entry, no DLL.

- The exe is one file you copied wherever you like.
- First run (after a successful pairing) creates `%AppData%\model-relay\config.json` (user only).
- If pairing succeeds it writes three **user-scope** environment variables: `OPENAI_BASE_URL`,
  `OPENAI_API_BASE`, `OPENAI_API_KEY`. Add `-noenv` to skip that. No admin rights are used or needed.

### 1.2 while running

- Visible: a console window. Invisible: LAN `/healthz` probes during the wizard, then four self-checks.
- No background service, no tray icon, no autostart. When the window closes the process is gone.
- Reads: its own `config.json`, optional `-ca` file. Does not read browser data, messengers or SSH keys.

### 1.3 uninstall (manual, three steps)

```powershell
# 1) config (holds the plaintext token)
Remove-Item -Recurse -Force "$env:APPDATA\model-relay"
# 2) the three user environment variables it wrote
[Environment]::SetEnvironmentVariable("OPENAI_BASE_URL", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_BASE", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", $null, "User")
# 3) then delete the exe itself
```

A new terminal should show nothing for `Get-ChildItem Env:OPENAI*`. There is no `uninstall` subcommand (F-13).

## 2. Ubuntu server (the .deb)

### 2.1 install (`sudo dpkg -i`, root required)

| Change | Detail |
| --- | --- |
| user + group `model-relay` | system account, nologin, home `/nonexistent`, no sudo |
| `/opt/model-relay/relay.py`, `translate.py` | programs (644 root:root) |
| `/usr/bin/model-relay` | admin command (755) |
| `/etc/model-relay/relay.env` | 600 root:root, config template |
| `/etc/model-relay/tokens` | created empty, 640 root:model-relay |
| two systemd units | installed and `enable`d (boot start); a **fresh** install is not started, an upgrade restarts |
| firewall / DNS / routing | **not touched** |

Run `sudo model-relay setup` afterwards to fill the config and start the service.

### 2.2 while running (two systemd services)

- `model-relay` (8080) and `model-relay-translate` (8081, only if enabled)
- run as `model-relay`, with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`;
  the only writable path is `/run/model-relay`
- writes: `internal.key` in `/run/model-relay`, journald log lines. **No conversation content.**

### 2.3 uninstall

```bash
sudo apt purge model-relay     # config, tokens and certs removed with it
```

`apt remove` keeps `/etc/model-relay` for an upgrade. `postrm purge` deletes `/etc/model-relay`,
`/run/model-relay` and the service user.

## 3. What both sides share

- No auto-update, no telemetry, no ads, no third-party dependencies at runtime (Python stdlib / Go stdlib).
- No file outside the lists above is read or written.
- Anything network-facing is authenticated except `/healthz`.

## 4. Back to original state (one line each)

- Ubuntu: `sudo apt purge model-relay`, then check `systemctl status model-relay`, `ls /etc/model-relay`, `getent passwd model-relay`
- Windows: the three steps in 1.3, then delete the exe
