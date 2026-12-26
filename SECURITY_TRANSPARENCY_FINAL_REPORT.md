# model-relay 安全透明化与系统影响——最终审计总报告

**中文** ｜ [English](SECURITY_TRANSPARENCY_FINAL_REPORT.en.md)

审计对象：`TaoByteDev/model-relay` main 分支，版本 **1.2.2**。
审计时 HEAD：`28c69f0`（本轮只新增文档，不改代码）。审计日：2026-12-26。
审计性质：**自审**。不是第三方审计，不出具任何“安全认证”。

本报告只回答两件事：这个软件到底会做什么，以及这些结论凭什么是真的。
每条结论后面的方括号是证据级别：`VERIFIED` / `CODE_REVIEWED` / `PARTIALLY_VERIFIED` / `NOT_VERIFIED` / `FAILED` / `NOT_APPLICABLE`。

---

## 1. 项目与审计版本

| 项 | 值 |
| --- | --- |
| 仓库 | https://github.com/TaoByteDev/model-relay （public） |
| 分支 / 版本 | main / 1.2.2 |
| 版本号三处 | `packaging/debian/control`、`relay.py`+`translate.py` 的 `VERSION`、`client/main.go` 的 `const version`，均为 1.2.2（`build.sh` 强制一致）【VERIFIED】 |
| 已发布 Release | v1.0.0、v1.1.0、v1.2.0。**1.2.1 与 1.2.2 没有发 Release、没有打 Tag**（用户明令不擅自发）【VERIFIED】 |
| 审计环境 | Linux 云主机，Python 3.12.11、Go 1.23.0（`/opt/go/bin`）、内核 6.6.95，**非 root、无 systemd、无图形界面、无外网** |
| 审计人 | 项目维护者本人 |

## 2. 审计范围

**在范围内：**

- `relay.py` 731 行（8080 网关，全文阅读）；`translate.py` 709 行（8081 翻译层，全文阅读）；`client/main.go` 824 行（Windows 向导，全文阅读）。
- `packaging/debian/` 全部：`control`、`postinst`、`prerm`、`postrm`、`model-relay.service`、`model-relay-translate.service`、`relay.env`、管理命令 `model-relay`。
- `build.sh`、`.github/workflows/release.yml`、`win/*.ps1`。
- `tests/` 全部（49 项）。

**不在范围内（真实情况）：**

- 上游模型服务本身（公司内网那个），看不到。
- Tailscale 自身实现。
- GitHub Actions 能不能真跑通（本 VM 无网、无凭据）。
- 已发布历史版本 v1.0.0 / v1.1.0 / v1.2.0 的二进制。

## 3. 软件完整行为清单

一句话：**一个只做转发的 HTTP 网关，一个只做翻译的 HTTP 层，一个只跑一次的 Windows 向导**。

| 模块 | 它做什么 | 它不做什么 |
| --- | --- | --- |
| `relay.py`（8080） | 校验令牌 → 把 Authorization 换成上游 key → 请求体原样转发到 `UPSTREAM_BASE` → 上游响应（含 SSE）流式回给客户端 | 不解析 prompt、不存 prompt、不做模型路由、不重试 |
| `translate.py`（8081） | 只把 `role=user` 的中文翻英文 → 发给 8080 → 把英文回复翻回中文 | 不碰 system/developer/assistant/tool；不改 tool_calls；不动图片 |
| `client/main.go` | 扫局域网找中继 → 四项自检 → 确认证书指纹 → 写 `%AppData%` 配置 + 用户环境变量 | 不装服务、不装驱动、不改系统代理/DNS/防火墙、不开机自启、不常驻 |
| deb 包 | 建系统用户 `model-relay`、装两个 unit、装管理命令 | 安装时 `systemctl enable`（开机自启），但**全新安装不立即启动**；配好后由 `setup` 拉起 |

详细表：`docs/SYSTEM_IMPACT.md`、`docs/NETWORK_BEHAVIOR.md`。

## 4. 文件系统访问清单

### Debian 端

| 路径 | 动作 | 触发 | 证据 |
| --- | --- | --- | --- |
| `/etc/model-relay/relay.env` | 读 | 启动 | 环境变量加载【VERIFIED】（实跑） |
| `/etc/model-relay/tokens` | 读（默认每 2s 重载，`TOKENS_RELOAD_SEC`） | 启动 + 定时 | 【VERIFIED】 |
| `/run/model-relay/internal.key` | 读写（已存在则沿用，不重建） | 启动 | `relay.py:260-289`，实跑后 0600、65 B【VERIFIED】 |
| `/etc/model-relay/{cert,key}.pem` | 读 | `tls on` 后 | `TLS_CERT/TLS_KEY`【CODE_REVIEWED】 |
| `/usr/bin/model-relay*`、`/lib/systemd/system/model-relay*.service` | 安装 | `dpkg -i` | deb 内容核对【VERIFIED】 |
| journald 日志 | 写 | 运行 | 只有 ts/客户端地址/方法/路径/状态/RPM/tok 指纹【VERIFIED】 |

不读任何其他路径；不读用户 home；不读 SSH 密钥；不读浏览器数据【CODE_REVIEWED】。
卸载（`apt purge`）删：两个 unit、两个脚本、`/etc/model-relay/*`、`/run/model-relay`、系统用户 `model-relay`【CODE_REVIEWED：读 postrm；未真跑 dpkg】。

### Windows 端

| 路径 / 位置 | 动作 | 触发 | 证据 |
| --- | --- | --- | --- |
| `%AppData%\model-relay\config.json` | 创建/读写（0600） | init / 向导 | `os.UserConfigDir()`【CODE_REVIEWED，用 XDG 验过路径逻辑】 |
| 用户环境变量 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `OPENAI_MODEL` | 写入（`setx`，用户级，`client/main.go:542`） | 向导确认后 | 【CODE_REVIEWED：无 Windows 机可实跑】 |
| 注册表 | 除用户环境变量（HKCU\Environment）不碰其他键 | — | 【CODE_REVIEWED】 |

不写系统目录、不写 Program Files、不建服务、不建计划任务、不建自启动项【CODE_REVIEWED】。
**卸载**：无 `uninstall` 子命令（F-13）；手动删 `%AppData%\model-relay` + 清三个变量，三步写进 `docs/SYSTEM_IMPACT.md`。

## 5. 系统修改清单

| 项 | 是否发生 | 条件 | 需管理员 | 可否拒绝 | 恢复 |
| --- | --- | --- | --- | --- | --- |
| 建系统用户/组 `model-relay` | 是 | `dpkg -i` | 是 | 不装就不建 | `apt purge` 删 |
| systemd unit ×2 | 是（安装时 `enable`，开机自启） | 安装；运行要配置好后 `setup` 启动 | 是 | `systemctl disable` + purge |
| 监听端口 8080 / 8081 | 是 | 服务启动 | 否（非特权端口） | 改 `LISTEN_PORT` / `LISTEN_HOST` | 停服务 |
| 防火墙规则 | **否** | — | — | — | — |
| 系统代理 / DNS | **否** | — | — | — | — |
| 系统证书存储 | **否**（自签证书不导入信任库） | — | — | — | — |
| 驱动 | **否** | — | — | — | — |
| Windows 服务 / 计划任务 / 开机启动 | **否** | — | — | — | — |
| PATH 修改 | **否**（只写自己的三个 `OPENAI_*` 变量） | — | — | — | 删变量 |

不能写“绝对不会”的项目（无 Windows 实机、无 systemd 实机）已标 `CODE_REVIEWED`，见第 17 章。

## 6. 网络连接清单

完整 11 条在 `docs/NETWORK_BEHAVIOR.md`，这里是概要：

| # | 方向 | 目标 | 触发 | 可关 | 证据 |
| --- | --- | --- | --- | --- | --- |
| 1 | 监听 | `0.0.0.0:8080`（可配） | 启动 | 改 `LISTEN_HOST` | 【VERIFIED】`ss -ltnp` |
| 2 | 监听 | `127.0.0.1:8081`（默认仅本机） | 启动 | 改 `LISTEN_HOST` | 【VERIFIED】 |
| 3 | 出 | `UPSTREAM_BASE`（内网/自定） | 每个模型请求 | 不可关（核心功能） | 【VERIFIED】真收到 body |
| 4 | 出 | `127.0.0.1:8080`（翻译层→网关，带内部凭据） | 每条翻译 | — | 【VERIFIED】mock 收到 3 条 |
| 5 | 出 | `translate.googleapis.com` | **仅** `TRANS_BACKEND=google` | 默认就是 off | 【NOT_VERIFIED：无外网】 |
| 6 | 出 | `tailscale.com` | 只在你手动跑 `model-relay doctor` 时 | 不跑就不发 | 【CODE_REVIEWED】 |
| 7 | 出 | 本机各网卡所在 /24 的 1–254 的 8080 | Windows 向导启动 | 不用向导 | 【CODE_REVIEWED：无 Windows】 |
| 8 | 出 | 用户填的中继地址 | 客户端每个请求 | — | 【CODE_REVIEWED】 |
| 9 | 出 | 同上（拿证书指纹） | `tls on` 首次 | — | 【CODE_REVIEWED】 |
| 10 | 遥测/崩溃上报/自动更新/统计上传 | **不存在** | — | — | 【CODE_REVIEWED：全库无对应调用】 |
| 11 | GitHub 访问 | **不存在** | — | — | 【CODE_REVIEWED】 |

动态上游：上游地址来自 `relay.env`，不接受请求参数指定，所以不存在“用户能让它连任意地址”的 SSRF 路径【CODE_REVIEWED】。DNS 解析跟着上游主机名走，项目本身不发额外 DNS 查询（除上述目标）【CODE_REVIEWED】。

## 7. 用户数据流向

详见 `docs/DATA_FLOW.md`。三句话：

1. 不开翻译层：`Windows → 8080 → 上游`，prompt 不落盘，只在上游服务端留痕。
2. 开翻译层：`Windows → 8081 →（译中文→英文）→ 8080 → 上游 →（译回中文）→ Windows`。中间转发的那份英文文本仍然只发给**同一个内网上游**。
3. 只有你显式 `model-relay google on` 之后，翻译文本才会发到 Google；此时**除了 prompt 文本，还有你的来源 IP**对 Google 可见【CODE_REVIEWED】。

日志里不会有 prompt：日志行只有地址/方法/路径/状态/耗时/RPM/令牌指纹【VERIFIED，实跑看过日志原文】。
回复内容、令牌全文、上游 key 不写日志【VERIFIED：grep 源码无对应打印】。

## 8. 第三方服务清单

| 第三方 | 什么时候用 | 发什么 | 能不能不用 |
| --- | --- | --- | --- |
| 上游模型供应商（公司） | 总是 | 你的完整请求（含 prompt） | 不能（这就是产品本体） |
| Google Translate | 仅手动开启后 | 待译文本（在 URL 参数里，F-09） | 能，默认不开 |
| Tailscale | 你要远程访问时 | 加密隧道流量 | 能，只走局域网就不需要 |
| GitHub | 只有你亲自 `git clone` / 下载 | 普通 HTTPS 请求 | 能 |
| 其他 | 无 | — | — |

本项目**没有**：账号体系、云同步、遥测 SDK、崩溃上报、广告、推广链接。

## 9. 权限和隔离情况

- **Debian**：服务以 `model-relay` 用户（nologin、home `/nonexistent`、无 sudo、无附加组）运行；unit 开了 `NoNewPrivileges` / `ProtectSystem=strict` / `ProtectHome` / `PrivateTmp` / `PrivateDevices`，可写只有 `/run/model-relay`。安装要 root，运行不要【CODE_REVIEWED：无 systemd 实机】。
- **Windows**：全程普通用户，不提权、不 UAC、不装服务【CODE_REVIEWED】。
- **隔离边界（说清楚）**：令牌之间是**逻辑隔离**（变量不共享、配额独立），不是容器级隔离；所有令牌共一个 Python 进程。
- **不隔离的部分**：防不住服务器 root（舅舅），也防不住同机同组进程读 `internal.key`（F-11）。

## 10. 依赖和供应链情况

- Python：**零第三方依赖**，只用标准库【VERIFIED：`py_compile` + 运行时只靠 stdlib 能起】。
- Go：**零第三方模块**，`go.mod` 无 `require`【VERIFIED：无网也能编译】。
- deb：`Depends: python3 (>= 3.8), adduser, passwd`【VERIFIED：`dpkg-deb -f`】。
- SBOM：`sbom/bom.json`（CycloneDX 1.5，`components: []` 是真实结果）【VERIFIED：`json.load` 通过】。
- 许可证：仓库**没有 LICENSE 文件**，SBOM 不声明许可证（不编造）。
- 依赖漏洞检查：没有第三方依赖，`pip-audit` / `govulncheck` 无可扫对象 → 【NOT_APPLICABLE】（工具本身本机也没装）。
- SHA-256：是完整性校验值，**不是数字签名**；deb 无 GPG 签名、exe 无代码签名（F-14）。

## 11. 安全漏洞清单

严重度：P0 阻断 / P1 高危 / P2 中 / P3 低 / P4 信息。**本轮 P0: 0，P1: 0，P2: 3，P3: 8，P4: 4，合计 15 条。**

| 编号 | 级别 | 问题 | 位置 |
| --- | --- | --- | --- |
| F-01 | P2 | 指纹固定模式不校证书有效期/主机名 | `client/main.go:103-118` |
| F-02 | P3 | README 示例令牌像真令牌 | `README.md:46,75` |
| F-03 | P3 | `relay.env` 注释与实现不符（重启不换 key） | `packaging/debian/relay.env:9` vs `relay.py:261` |
| F-04 | P2 | 向导扫 /24 全段，无开关 | `client/main.go:300-343`、`:715` |
| F-05 | P3 | 首次信任 TOFU 可被中间人误导 | `client/main.go:136-157` |
| F-06 | P3 | `/healthz` 无鉴权且报版本号 | `relay.py:428-433` / `translate.py:378-381` |
| F-07 | P3 | 自定义头（含 Cookie）透传上游 | `relay.py:571-580` |
| F-08 | P3 | 不校 Host 头 / 无 DNS rebinding 防护 | 两服务 |
| F-09 | P3 | Google 后端把文本放 URL query | `translate.py:170-174` |
| F-10 | P3 | 翻译失败 fail-open（原文直发） | `translate.py:233-236` |
| F-11 | P4 | `internal.key` 同组可读 | `relay.py:70,260-289,370-373` |
| F-12 | P2 | Windows 客户端零测试 | `client/` |
| F-13 | P3 | 客户端无卸载命令 | `client/main.go`（setx `:542`） |
| F-14 | P4 | deb 无 GPG 签名、exe 无代码签名 | `build.sh` / CI |
| F-15 | P4 | 转发路径未规范化 | `relay.py:562-569` |

详细复现与代码位置：`docs/SECURITY_AUDIT_REPORT.md`。

## 12. 已修复问题（前两轮，有测试）

| # | 问题 | 修法 | 测试 |
| --- | --- | --- | --- |
| 1 | `TOKENS_FILE` 读失败静默变无认证 | 失败即 exit(2)，无有效令牌也 exit(2) | `test_no_valid_tokens_refuse_start` 等 |
| 2 | `translate.py` 用单一旧令牌，新令牌不能访问 8081 | 改为与 8080 同一套多令牌校验 | `test_translate_accepts_multi_token` |
| 3 | `/healthz` 泄露 `UPSTREAM_BASE` | 只回 `ok/version/role/auth` | 实跑见过报文 |
| 4 | 默认走 Google 翻译 | 默认改 `upstream`，google 需显式 | README + 默认值 |
| 5 | URL 查询参数被丢 | 保留 `?` 后的部分并拼回上游 | `test_query_string_forwarded` |
| 6 | 请求传输方式不明确（请求体静默丢） | 非 identity 的 `Transfer-Encoding` → 411；坏 CL → 400；超限 → 413 | 边界测试组 |
| 7 | 翻译层无请求体上限 | `TRANS_MAX_BODY_MB`，读前 fail fast | 测试覆盖 |
| 8 | `release.yml` 写死 v1.2.0 Tag | 改为读三处版本号保持一致后动态出 Tag | 【NOT_VERIFIED：无 CI 可跑】 |
| 9 | CORS 默认全开风险 | 默认不开，需要才配 `CORS_ORIGIN` | 代码 |
| 10 | 客户端默认 `InsecureSkipVerify: true` | 删掉无条件跳过，改三档：CA 完整校验 / 指纹固定 / 系统根 | `test_tls_*` + 真证书实跑 |
| 11 | 证书变了静默接受 | 指纹不匹配就报错并提示重新 `tls on` | 实测三种场景 |
| 12 | 翻译层改写 system/assistant 消息 | 只改 `role=user` | 6 条回归测试 + 三进程实测（mock 收到的 system 原文未变） |
| 13 | `spoke_zh` 看全历史误判 | 只看当前 user 输入 | 回归测试 |
| 14 | 内部翻译调用额外扣 RPM | 一本账记在 relay；`X-Internal-Call` + 内部凭据可凭证；伪造头照扣 | RPM 测试组 |

v1.2.1 / 1.2.2 的逐项原文报告保留在提交 `28c69f0` 的 `SECURITY.md` 里（本轮重写为新八节结构，旧内容不删）。

## 13. 未修复问题（15 条）

全部 P2 及以下，未修的统一原因：用户规则要求“先展示重大问题，再改代码”；这些都会影响已记录的产物哈希与三处版本一致性，需人工审查后拍板。逐条修复方案在 `docs/SECURITY_AUDIT_REPORT.md` 第四节末。

最该先修的三条：

1. **F-01**（约 10 行）——证书过期仍可连。
2. **F-12**——客户端零测试，证书逻辑只靠手测。
3. **F-04**——向导无提示就扫全段。

## 14. 测试结果

真实命令与输出全文：`docs/TEST_EVIDENCE.md`。

| 项 | 命令 | 结果 |
| --- | --- | --- |
| Python 编译 | `python3 -m py_compile relay.py translate.py tests/*.py` | 全过【VERIFIED】 |
| 单元/集成测试 | `python3 -m unittest discover -s tests -v` | **Ran 49 tests — OK**（本地 8.525s；远端 clone 8.410s OK）【VERIFIED】 |
| Go 静态检查 | `go vet ./...` | 无输出【VERIFIED】 |
| Go 测试 | `go test ./...` | `[no test files]` → 客户端无测试（F-12）【NOT_APPLICABLE / 缺口】 |
| Go 编译 | `GOOS=windows go build -trimpath -ldflags "-s -w"` | 5,821,952 B 成功【VERIFIED】 |
| 打包 | `bash build.sh` | exe + deb 均成功；deb 24,696 B【VERIFIED】 |
| 三进程实测 | mock 19101 + relay 19102 + translate 19103 | 监听地址、文件权限、日志、翻译链路均符合预期【VERIFIED】 |
| Secret 扫描 | `grep` 高危模式 | 仅 README 两个示例值（F-02），无私钥、无真 key【VERIFIED】 |

**未通过项：无。未执行项：见第 17 章。**

## 15. 安装与卸载验证

| 场景 | 状态 | 说明 |
| --- | --- | --- |
| Debian 包结构 | 已验【VERIFIED】 | `dpkg-deb -c/-f` 看过内容与依赖；脚本 755、`relay.env` 600 |
| Debian 真安装 | **未验**【NOT_VERIFIED】 | 本机非 root、无 systemd，不能 `dpkg -i` |
| Debian 卸载/残留 | **未验**【NOT_VERIFIED】 | 只读了 postrm 逻辑，没真 purge |
| Windows 安装前/后 | **未做**【NOT_VERIFIED】 | 无 Windows 实机/虚拟机 |
| Windows 运行监视 | **未做**【NOT_VERIFIED】 | 同上 |
| Windows 卸载与残留 | **未做**【NOT_VERIFIED】 | 同上 |

→ **Windows 虚拟机测试：未完成。** 这是本轮最大的验证缺口。

## 16. 剩余风险

1. 只有 Linux 一侧被实测，所有 Windows 侧结论都停在“读代码”。
2. 上游模型服务到底记多少、存多久，不可控、不可验。
3. 有 root 的舅舅在信任边界之外：他能看、能改、能重放。
4. 同一令牌多人共用时无法区分是谁在用（日志只有指纹）。
5. 自签证书过期后仍能连（F-01）。
6. 翻译层 fail-open，上游可能收到本应翻译但没翻的中文（F-10）。
7. 翻译层默认只听 127.0.0.1，意味着要么同机跑，要么你手动改对外（或走 Tailscale）。

## 17. 无法验证的内容（清单）

| 内容 | 为什么 |
| --- | --- |
| Windows 客户端一切运行时行为（注册表、环境变量、文件访问、网络扇出） | 无 Windows 环境【NOT_VERIFIED】 |
| 真 `dpkg -i` / `apt purge` 流程 | 非 root + 无 systemd【NOT_VERIFIED】 |
| systemd 沙箱选项是否真的生效 | 无 systemd【NOT_VERIFIED】 |
| 全系统抓包（是否有未声明连接） | 无 root、无 tcpdump 权限【NOT_VERIFIED】 |
| Google 翻译真实可用性与返回格式 | 本机无外网【NOT_VERIFIED】 |
| `tailscale.com` 连通性检查的实际结果 | 无外网【NOT_VERIFIED】 |
| Actions 发版流程 | 无 CI 凭据、不能触发【NOT_VERIFIED】 |
| 构建可复现性（两次构建字节一致） | 未做双跑比对，Go 默认也不保证【NOT_VERIFIED】 |
| 对抗真实漏洞利用的渗透效果 | 未做渗透测试【NOT_APPLICABLE】 |

## 18. 对普通用户的影响说明

白话版在 `TRANSPARENCY.md`，三句话：

- 它不会偷看你的文件、不扫你硬盘、不上传任何统计、不后台联网、不自动更新。
- 它会把你发给模型的每一句话原样转给那台上游服务器，那就是它的全部工作。
- 翻译层如果开了 Google，你的句子会额外去一趟 Google；不开就不去。

## 19. 发布前必须完成的事项

从现在到可以发 1.2.2 Release，还差：

1. 人工审查本报告与审计报告，对 F-01 / F-04 / F-12 拍板是否先修。
2. 至少在**一台真 Windows**上跑一遍向导，记录安装前/后、运行中、卸载后四段变化（任务书第五阶段要求）。
3. 在**一台真 Debian/Ubuntu**上 `dpkg -i` → `systemctl start` → `apt purge` 走一遍，看残留。
4. 决定 `release.yml` 的动态 Tag 写法是否已在 CI 验证过（本次无法验）。
5. 决定是否给 deb 加 GPG 签名（F-14）。
6. 发版后把真实产物的 SHA-256 写进 Release notes（不能先说后补）。

## 20. 最终审计结论

### 结论一：源码审计结论

**没有发现 P0/P1 级问题。** 认证强制、令牌隔离、RPM 一本账、消息角色边界、请求边界处理、SSE 转发这六项有测试覆盖且实测通过。
剩余 15 条（P2:3 / P3:8 / P4:4）已逐条列出、带行号、带修复方案，处于“待人工拍板”状态。
证据级别：整体 `CODE_REVIEWED` + 关键项 `VERIFIED`。**不是“已审计安全”。**【PARTIALLY_VERIFIED】

### 结论二：运行时行为验证结论

**Linux 侧已实测：** 监听地址、文件权限、日志内容、上游真实收到什么、翻译层只改 user 消息——都是真起进程看到的结果。
**Windows 侧与 systemd 侧未验证：** 无环境，不能声称已验证。
因此运行时结论只能覆盖“Linux 上跑服务端”这一层。【PARTIALLY_VERIFIED】

### 结论三：发布文件可信度结论

本项目当前**没有发布 1.2.2 产物**，所以没有可评估的官方二进制。
本地构建产物（仅供本机核对）：

| 产物 | 大小 | SHA-256 |
| --- | --- | --- |
| `modelrelay.exe` | 5,821,952 B | `7d8135d0d59a2fe029bc1ed21a02bfff8c09e263902ab5d89803366e6abd20e9` |
| `model-relay_1.2.2_all.deb` | 24,696 B | `1673178f94d014da576c3bde7e15ddcac81a4a5d52ce7c18a394c82b25704d44` |

这两个哈希能证明的东西只有一样：**同一台机器、同一份源码、重跑同样命令时的完整性对比**。它们**不能**证明：

- 构建者没在源码里埋东西（哈希不是签名）。
- 发布者发布的就是这份源码编的（需可复现构建 + 发布流程审计）。
- 二进制安全（只代表字节没变）。

结论：**发布文件可信度 = 无法评估**（无发布产物）；本地产物完整性 = 自行核对【NOT_APPLICABLE / 部分 VERIFIED】。

---

三个结论不合并。一句话总结：**代码层面没找到高危，Linux 服务端行为已实测，Windows 和安装流程没验、不能说安全，没有任何官方产物可供信任判断。**
