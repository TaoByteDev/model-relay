# Transparency notes (for normal users)

The Chinese original is `TRANSPARENCY.md`. No jargon. One question only: what does this thing do
after it is installed.

## What it is

A bridge. The model service on that Ubuntu box is normally reachable from that machine only. Install
this and your Windows can use it like ChatGPT - with one doorman in between that lets nobody in
without a key.

## What it is not

- **It is not a VPN or proxy.** It does not route your general traffic and does not change your network settings.
- **It is not mining / adware / analytics.** It installs nothing extra and sends nothing to the author (the author has nothing to receive it with).
- **It does not make the model correct**, and it does not stop the company from seeing your conversations (the model is theirs, the text necessarily passes through their service).
- **It is not "absolutely secure".** The last section lists plainly what it cannot do.

## What installation does (the Ubuntu box)

`sudo dpkg -i xxx.deb` will:

1. Create a system user `model-relay` (no login, no home directory) - the service never runs as root.
2. Put the two programs in `/opt/model-relay/` and the admin command in `/usr/bin/model-relay`.
3. Create `/etc/model-relay/`: one config file (600, root only) and one token file (640).
4. Register the systemd unit and `enable` it (so it would start at boot), but a **fresh install does not start it** - there are no tokens yet.
5. Not touch the firewall, DNS, network settings or anything else on the machine.

Then `sudo model-relay setup` asks three questions: upstream URL, upstream key, allowed models.
It prints the base URLs and a token, and starts the service. That is all.

## What running does

- Ubuntu gains one or two background processes (8080 gateway, 8081 translator; the latter is optional).
  They only listen on ports and never walk your filesystem.
- Double-clicking `modelrelay.exe` first "knocks on doors" around your LAN: it asks the `/healthz` of
  port 8080 on all 254 addresses of its own subnet. **Those 254 requests really are sent.** If nothing
  answers you type the address manually. **If you do not want the scan, skip the wizard and use
  `modelrelay init -base ... -token ...`.**
- After pairing it stores `%AppData%\model-relay\config.json` (contains your token) and writes three
  `OPENAI_*` **user** environment variables so other tools pick them up. Add `-noenv` to skip that.

## Which files it looks at

| Side | What | Why |
| --- | --- | --- |
| Ubuntu | `/etc/model-relay/relay.env`, `tokens`, optional `tls/` | config and tokens, required |
| Ubuntu | not your home directory, not `/root` (`ProtectHome=true`) | - |
| Windows | its own `config.json`; the `-ca` certificate file you name | those two only |
| Windows | no browser data, no WeChat, no SSH keys | - |

## Where it connects

Four places:

1. **The relay on your Ubuntu box** (the address you enter).
2. **The intranet model service** on that box (the upstream you entered during setup).
3. **The LAN scan** when the Windows wizard starts (asks `/healthz` on port 8080 only; sends none of your data).
4. **Google Translate** - off by default. Only if you write `TRANS_BACKEND=google` yourself, and then every
   sentence you ask it to translate goes to Google. Default: not connected.

No telemetry, no crash reporting, no auto-update, no ad SDK.

## Where your words go (with the translate layer on)

```
you type Chinese -> translated to English -> model answers in English -> translated back to Chinese
```

By default that translation is done by the same intranet model, so nothing leaves the company.
Only **your own current message** is translated; the system persona, earlier answers and tool results
are left alone.

With the translate layer off, what you type is what the model gets.

## Does it collect your data

No. The author has no server and there is no upload code.
Two things you should still know:

- Your words necessarily pass through the company machine; the company-side service can see them.
- Anyone with root on the relay box can read traffic and change code. Encryption does not solve that.

## Is there a background process

- Ubuntu: yes, the systemd unit(s). Visible with `systemctl status model-relay`.
- Windows: **no**. The exe exits when done; nothing resident, no autostart.

## How to turn it off

- Temporary: `sudo model-relay off` (or `systemctl stop model-relay model-relay-translate`).
- Translation only: `sudo model-relay translate off`.
- Windows: close the window; nothing runs in the background.

## How to uninstall

**Ubuntu**

```bash
sudo apt purge model-relay      # removes config, tokens and certificates too
```

Use `apt remove` if you want to keep `/etc/model-relay` for an upgrade.

**Windows** (no one-click uninstall; three manual steps)

```powershell
Remove-Item -Recurse -Force "$env:APPDATA\model-relay"
[Environment]::SetEnvironmentVariable("OPENAI_BASE_URL", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_BASE", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", $null, "User")
```

Then delete the exe.

## How to verify nothing was left behind

Ubuntu:

```bash
systemctl status model-relay          # should be not-found / inactive
ls /etc/model-relay 2>&1              # after purge: No such file
ls /opt/model-relay 2>&1              # same
getent passwd model-relay             # no output
```

Windows:

```powershell
dir "$env:APPDATA\model-relay"        # should not exist
Get-ChildItem Env:OPENAI*             # empty in a new window
```

## What it still cannot do (read this part)

1. **Root on the relay box sees everything.** Relay and model service share the machine; root can sniff and edit.
2. **The model belongs to the company.** Your prompt must pass through their service; client-side encryption cannot avoid that.
3. **First trust relies on your eyes.** Self-signed certificates are trusted by fingerprint; confirm the wrong one once and you are wrong forever.
4. **Quotas live in memory.** A restart resets them; this is not a persistent quota.
5. **The 254 probe requests really go out.** Use the command line if that is not acceptable.

If any of these is unacceptable to you, do not install it. That is better than regretting it later.
