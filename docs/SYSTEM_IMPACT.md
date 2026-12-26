# 系统影响清单（SYSTEM_IMPACT）

**中文** ｜ [English](SYSTEM_IMPACT.en.md)

审计版本：1.2.2。所有“会发生”的条目都注明触发文件；没拿到实测的明确写 `NOT_VERIFIED`。
本文不写“只影响必要部分”这种空话，逐项列。

## 一、Windows 客户端（modelrelay.exe，单文件，无安装程序）

### 1.1 安装时

| 项 | 是否发生 | 说明 |
| --- | --- | --- |
| 写入 Program Files / 系统目录 | 否 | 就是一个 exe，放哪都行，不写系统目录（`CODE_REVIEWED`） |
| 创建卸载记录 / 安装服务 | 否 | 没有 MSI/安装器 |
| 轮求管理员权限 | 否 | 无 manifest 提权，全程普通用户（`CODE_REVIEWED`） |
| 开机启动项 | 否 | 不改 Run 键、不放启动文件夹 |
| 驱动 | 否 | — |

### 1.2 运行时

| 项 | 是否发生 | 触发位置 | 说明 / 恢复 |
| --- | --- | --- | --- |
| 写配置文件 | 是 | `saveCfg()`，`client/main.go:229` | `%AppData%\model-relay\config.json`，文件 0600、目录 0700。含明文令牌。删文件即可清除 |
| 写用户环境变量 | 是（默认） | `setEnv()` → `setx`，`client/main.go:542` | 写 `OPENAI_BASE_URL` / `OPENAI_API_BASE` / `OPENAI_API_KEY` 三个**用户级**变量。预期落在 `HKCU\Environment`。**未在 Windows 实机验证注册表落点**（`NOT_VERIFIED`）。不想写就 `init -noenv`；撤销：`setx 变量名 ""` 或系统属性里删 |
| 改 PATH | 否 | — | 只动上逃 3 个变量，不碰 PATH |
| 改系统代理 / DNS / 防火墙 | 否 | — | 无 netsh / firewall / WinHTTP 调用 |
| 建 Windows 服务 / 计划任务 | 否 | — | 无 sc create / schtasks |
| 改系统证书根存储 | 否 | — | `-ca` 只把 PEM 读进内存，不导入证书库 |
| 读其他程序/浏览器/SSH 数据 | 否 | — | 只读自己的 `config.json` 和用户指定的 `-ca` 文件 |
| 常驻后台 | 否 | — | 前台进程，跑完就退；无倒计时/守护 |
| 自动更新 | 否 | — | 无任何更新端点请求 |
| 联网 | 是 | `scan()` / `checkAll()` | 详见 `docs/NETWORK_BEHAVIOR.md` 8~10 条 |

### 1.3 卸载（当前没有 uninstall 命令，只能手动）

这是一个真实缺口：客户端**提供不了“一键卸载”**，因此下面给的是手工步骤（`CODE_REVIEWED`）。

```powershell
# 1) 删配置（里面存着明文令牌）
Remove-Item -Recurse -Force "$env:APPDATA\model-relay"

# 2) 清掉它写过的那三个用户环境变量
[Environment]::SetEnvironmentVariable("OPENAI_BASE_URL", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_BASE", $null, "User")
[Environment]::SetEnvironmentVariable("OPENAI_API_KEY", $null, "User")

# 3) 删 exe 本体（你自己放的那个文件）
```

残留检查：`dir "%APPDATA%\model-relay"` 应该报“找不到”；`Get-ChildItem Env:OPENAI*` 在新开的窗口应该空。

## 二、Ubuntu 服务端（.deb）

### 2.1 安装（`sudo dpkg -i`，必须 root）

| 动作 | 详情 | 文件 |
| --- | --- | --- |
| 建系统组 | `model-relay`（system group） | `postinst:4-6` |
| 建系统用户 | `model-relay`，`--no-create-home`，home `/nonexistent`，shell `nologin` | `postinst:7-10` |
| 写 `/opt/model-relay/` | `relay.py` / `translate.py`，644 root:root | `build.sh:40-41` + `postinst:12-14` |
| 写 `/etc/model-relay/` | `relay.env`（600）、空 `tokens`（640 root:model-relay） | `postinst:15-24` |
| 写 `/usr/bin/model-relay` | 管理命令，755 | `build.sh:44` |
| 写 systemd 单元 | `model-relay.service`、`model-relay-translate.service` | `build.sh:42-43` |
| 改 systemd 状态 | `daemon-reload` + `enable model-relay` | `postinst:26-27` |
| 自动启动 | **只在已有真令牌时才拉起**（全新安装不启） | `postinst:31-35` |
| 改防火墙 / DNS / 网络配置 | **不改** | 无 iptables/nft/resolv.conf 操作 |

`Installed-Size` 字段：control 里没写，`dpkg-deb -f` 因此不返回（不影响安装）。`CODE_REVIEWED`。

### 2.2 运行时（两个 systemd 服务）

| 项 | relay（8080） | translate（8081） |
| --- | --- | --- |
| 运行用户 | `model-relay`（非 root） | 同左 |
| 能写的目录 | `/run/model-relay`（`RuntimeDirectory`，0750） | 同左 |
| `ProtectSystem` | `strict`（除 `/run`、`/tmp` 外全只读） | 同左 |
| `ProtectHome` | `true` | `true` |
| `NoNewPrivileges` / `RestrictSUIDSGID` / `MemoryDenyWriteExecute` | 均开 | 均开 |
| `RestrictAddressFamilies` | `AF_INET AF_INET6 AF_UNIX` | 同左 |
| 监听 | `0.0.0.0:8080`（可改） | `0.0.0.0:8081`（可改） |
| 重启策略 | `Restart=always` | 同左 |
| 实际验证 | 单元文件只能 `systemd-analyze verify` 级别检查；本审计环境无 systemd，**未做真实开机/重启验证**（`NOT_VERIFIED`） | 同左 |

### 2.3 卸载

| 命令 | 会发生什么 |
| --- | --- |
| `sudo apt remove model-relay` | `prerm` 停并 disable 两个服务；包内文件（`/opt/model-relay`、`/usr/bin/model-relay`、两个 unit）被删；**`/etc/model-relay` 保留**（conffiles 语义 + 里面是真 key） |
| `sudo apt purge model-relay` | 额外执行 `postrm purge`：`rm -rf /etc/model-relay`（含 tokens、证书私钥），并删 `model-relay` 用户与组 |
| 残留 | `/run/model-relay`（tmpfs，重启即没）；journald 历史日志（需 `journalctl --vacuum-time=1d` 自己清） |

实测状态：`dpkg-deb -c` / `-e` / `-f` 已核对文件布局与权限；**未在真机做安装/卸载回合**（当前环境非 root 且无 systemd）→ `NOT_VERIFIED`。

## 三、两边的共同点

- 不装驱动、不装内核模块、不改系统证书库、不改代理、不改 DNS、不改防火墙、不建计划任务。
- 不在后台静默驻留：Windows 端是前台进程；Ubuntu 端的两个进程由 systemd 管，看得见、可 `systemctl status`。
- 所有持久数据只在自己专属目录：`/etc/model-relay/`、`/run/model-relay/`、`%AppData%\model-relay\`。

## 四、恢复原状（一句话版）

- Windows：删 `%AppData%\model-relay` + 清 3 个 `OPENAI_*` 用户变量。
- Ubuntu：`sudo apt purge model-relay`。
