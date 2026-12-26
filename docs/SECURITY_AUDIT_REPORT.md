# 安全审计报告（v1.2.2）

**中文** ｜ [English](SECURITY_AUDIT_REPORT.en.md)

- 审计对象：`TaoByteDev/model-relay`，main 分支，版本 1.2.2
- 审计时 HEAD：`28c69f0`（代码来自 `631f726` relay.py、`45fe194` client/main.go、`659d202` translate.py、`4f85c5e`/`881e5d3` 新增测试、`ca69bf4` 管理命令；之后的提交只是文档，不改代码）
- 审计时间：2026-12-26
- 审计工具：python3、unittest、py_compile、go vet、go build、openssl、dpkg-deb、ss、curl、grep（无静态分析器，无 fuzzer）
- 审计人：本项目维护者（自审，不是第三方审计）
- 环境：Linux 云主机，Python 3.12.11 / Go 1.23.0，非 root，无 systemd，无外网

## 一、审计范围

| 在范围 | 不在范围 |
| --- | --- |
| `relay.py`（网关，731 行） | 上游模型服务本身的实现 |
| `translate.py`（翻译层，709 行） | 公司内网网络环境 |
| `client/main.go`（Windows 客户端，824 行） | Tailscale 自身 |
| `packaging/debian/*`（control、postinst/prerm/postrm、两个 unit、管理命令） | GitHub Actions 的真实执行 |
| `build.sh`、`.github/workflows/release.yml` | 已发布历史旧版本二进制 |
| `tests/` 全部测试 | — |
| 文档与配置默认值 | — |

## 二、审计方法

1. 全文阅读上述源码（不是看报告推断）。
2. 跑实际命令：`py_compile`、`unittest`（49 项）、`go vet`、`GOOS=windows go build`、`bash build.sh`、`dpkg-deb` 结构核对、secret 扫描。
3. 真起三个进程（mock 上游 + relay + translate）观察实际行为、监听地址、落盘文件、日志内容、上游收到的 body。
4. 在远端 clone 上重跑同一套测试，确认“仓库里的代码”能过。
5. 未做：Windows 实机、抓包、真 systemd、真 `dpkg -i`。原因写在第六节。

## 三、逐项检查结果

等级：`F-nn` 见第四节。状态：`已修` 指 1.2.1/1.2.2 已改并有测试；`未修` 指本轮发现、待人工确认。

| # | 检查项 | 方法 | 结论 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 身份认证与授权 | 代码 + 测试 | 无令牌拒绝启动；非 `/healthz` 全部 401；多令牌隔离；`/whoami` 只看自己 | `VERIFIED` |
| 2 | 令牌存储与日志脱敏 | 代码 + 实跑 | 令牌文件 640 root:model-relay；日志只 6 位指纹；无 prompt | `VERIFIED` |
| 3 | HTTPS 证书验证（客户端） | 代码 + 真证书实测 | 三档：CA 完整校验 / 指纹固定 / 系统根。无条件跳过已删 | `VERIFIED`（自签 + 错配场景）；有效期校验缺失见 F-01 |
| 4 | TLS 配置 | 代码 | 服务端最低 TLS1.2；客户端 `MinVersion: TLS1.2` | `CODE_REVIEWED` |
| 5 | 上游地址校验 | 代码 | 上游只能来自 `relay.env`，不受请求控制；不存在 SSRF 到任意地址 | `CODE_REVIEWED` |
| 6 | SSRF 风险 | 代码 | 同上；请求路径可含未规范化的 `..`（F-15） | `CODE_REVIEWED` |
| 7 | DNS rebinding | 代码 | 无 Host 头校验（F-08）；但需 Bearer 令牌 + CORS 默认关 | `CODE_REVIEWED` |
| 8 | 请求边界/走私 | 代码 + 测试 | 不支持的 `Transfer-Encoding` → 411；坏 CL → 400；超限 → 413；短体 → 400（`relay.py:506-558`） | `VERIFIED` |
| 9 | 请求头转发 | 代码 | `STRIP_REQUEST` 剔 hop-by-hop/host/authorization/x-api-key/content-length/accept-encoding（`relay.py:93-94`）；其余（含 Cookie）透传（F-07） | `VERIFIED`（部分） |
| 10 | 请求体大小限制 | 代码 + 测试 | relay 32MB（`relay.py:76`）、translate 32MB（`translate.py:63`），可配；读前 fail fast | `VERIFIED` |
| 11 | SSE 流式 | 代码 + 实测 | `read1()` 逐块、chunked、`no-cache`、`X-Accel-Buffering:no`；翻译层补发 finish_reason/usage | `VERIFIED` |
| 12 | 错误处理 | 代码 | 上游不可达 502；并发队列满 429；客户端断开不刷栈 | `CODE_REVIEWED` |
| 13 | 并发与资源耗尽 | 代码 | `MAX_CONCURRENT=8`（`relay.py:97`）+ 排队超时；`LimitNOFILE=8192`；线程型服务（有上限） | `CODE_REVIEWED` |
| 14 | RPM 限流语义 | 代码 + 测试 | 一本账记在 relay；内部翻译不扣；伪造头照扣 | `VERIFIED` |
| 15 | 消息角色区分 | 代码 + 实测 | 只翻 `role=user`；system/developer/assistant/tool 不动 | `VERIFIED` |
| 16 | 翻译数据隐私边界 | 代码 | 默认 `upstream`（不出内网）；`google` 必显式（F-09） | `CODE_REVIEWED` |
| 17 | 配置文件权限 | 实跑 + 代码 | relay.env 600、tokens 640、internal.key 600、Windows config.json 600 | `VERIFIED`（Linux 侧） |
| 18 | 敏感信息泄露 | 扫描 + 实跑 | 仓库无真 key；README 示例令牌易误判（F-02）；`/healthz` 报版本（F-06） | `VERIFIED` |
| 19 | 第三方依赖与供应链 | 代码 | Python 零第三方依赖（仅标准库）；Go 仅标准库；无 `require` 条目 | `VERIFIED` |
| 20 | 安装/更新/卸载脚本 | 代码 + 包结构 | postinst 建专用用户并 `systemctl enable`（开机自启），但全新安装不立即启动；purge 清配置；deb 未签名（F-14） | `PARTIALLY_VERIFIED` |

## 四、发现的问题

严重度：P0 阻断 / P1 高危 / P2 中 / P3 低 / P4 信息。本轮**没有 P0、P1**。行号均已 Grep 复核。

| 编号 | 严重度 | 问题 | 位置 | 状态 |
| --- | --- | --- | --- | --- |
| F-01 | P2 | 指纹固定模式下**不校验证书有效期与主机名**（`InsecureSkipVerify: true` + 只比 SHA-256）。证书过期后仍然能连 | `client/main.go:103-118` | 未修 |
| F-02 | P3 | README 里的示例令牌是 48 位十六进制，长得像真令牌，易被当成泄露或直接拿来用 | `README.md:46,75` | 未修 |
| F-03 | P3 | `relay.env` 注释写“重启就换新的，不落盘”，实现是“已有则沿用”（`relay.py:261` 的 docstring 自己写的是“重启不换钥匙”） | `packaging/debian/relay.env:9` | 未修（README/SECURITY 已改口） |
| F-04 | P2 | Windows 向导启动即扫本机所在 /24 全段（254×N 个 GET），无开关、无速率限制（128 并发） | `client/main.go:300-343`、调用点 `:715` | 未修（已写入透明文档） |
| F-05 | P3 | `fetchCert()` 为拿指纹跳过证书校验；首次信任时若已在中间人网络中，会信任错证书（TOFU 固有） | `client/main.go:136-157`（跳过在校验在 `:147`） | 未修（设计取舍，已文档化） |
| F-06 | P3 | `/healthz` 无鉴权且报精确版本号，可被用来做版本指纹识别 | `relay.py:428-433`、`translate.py:378-381` | 未修（有意保留，便于探活） |
| F-07 | P3 | relay 把客户端除黑名单外的**所有头**（含 Cookie、Referer）透传给上游 | `relay.py:571-580` | 未修（可能需要透传自定义头） |
| F-08 | P3 | 两个服务都不校验 `Host` 头，无 DNS rebinding 防护；靠令牌 + CORS 关闭兼容 | `relay.py`、`translate.py` 全文 | 未修 |
| F-09 | P3 | `google` 后端把待翻译文本放进 URL query，会进第三方访问日志（即使走 HTTPS） | `translate.py:170-174` | 未修（该接口本身只支持这种用法） |
| F-10 | P3 | 翻译失败是 fail-open：原样把中文发给上游，只打一条 WARN | `translate.py:233-236` | 未修（保可用性，有意选择） |
| F-11 | P4 | `internal.key` 对 `model-relay` 组可读，同机同组进程可伪造内部调用 | 常量 `relay.py:70`；生成/读取 `:260-289`；校验 `:370-373` | 已文档化 |
| F-12 | P2 | **Windows 客户端零自动化测试**（`go test` 输出 `[no test files]`），证书逻辑只靠手工实跑 | `client/` | 未修（本轮缺口） |
| F-13 | P3 | 客户端没有 `uninstall` 子命令，卸载靠手动三步 | `client/main.go`（setx 在 `:542`） | 未修（文档给了步骤） |
| F-14 | P4 | deb 包未做 GPG 签名；仓库也不提供签名公钥 | `build.sh` / CI | 未修 |
| F-15 | P4 | 转发路径未规范化（`..`、`//` 原样传给上游），上游可能解释为其他端点 | `relay.py:562-569` | 未修 |

### 本轮没有修代码的原因（不掩饰）

用户下发的规则是“先审计，再制定整改计划；先展示重大问题，再修改代码”。本轮没有 P0/P1，
上面 15 条全是 P2 及以下，而且其中任何一条改动都会改变 `relay.py` / `translate.py` / `client/main.go`
的内容，进而改变本轮已记录的产物 SHA-256 与版本号。在没拿到人工审查意见前我选择**不改**，
把修复方案写清楚，等拍板。

### 推荐的修复顺序（待确认）

1. **F-01**（P2，约 10 行）：`VerifyConnection` 里加 `now.Before(NotBefore)||now.After(NotAfter)` 判定，过期就报错，并提示重新 `tls on`。这是真正的安全缺口。
2. **F-12**（P2）：给客户端加 `main_test.go`，至少覆盖 `normalizePin` / `tlsFor` 三档 / `normBase` / `baseURL`，让证书逻辑不再只靠手工。
3. **F-04**（P2）：向导加开关 `-noscan`，或首次运行先问一句“要扫局域网吗”；并把并发降到 32。
4. **F-03**（P3，一行注释）：改 `relay.env` 注释为“开机重建、已有则沿用”。
5. **F-02**（P3）：README 示例改成 `<48位十六进制令牌>` 占位符。
6. 其余 P3/P4 可选：Host 头白名单、google 改 POST 体、路径规范化、deb 签名。

## 五、复现步骤（关键几条）

**F-01（指纹固定不校期）**

1. 用 `openssl req -x509 -days 0 ...` 造一张刚过期的自签证书（或把系统时间往后调）。
2. `TLS_CERT/TLS_KEY` 指向它，起 relay。
3. `modelrelay init -base https://127.0.0.1:18443 -token …`，确认指纹后保存。
4. `modelrelay check` → 预期应该失败，**实际会连通**（只要指纹对）。

**F-04（扫描扇出）**

1. 在隔离 VM 中抓包：`tcpdump -ni any 'tcp[tcpflags] & tcp-syn != 0 and port 8080'`。
2. 双击 `modelrelay.exe` 进向导。
3. 看到同网段 254 个地址的 SYN。

**F-12（客户端无测试）**

```bash
cd client && go test ./...
# ?   modelrelay  [no test files]
```

## 六、审计限制

1. **没有 Windows 实机/虚拟机**。客户端所有“写入注册表环境变量”“卸载后残留”的结论都是
   代码审查 + Windows 行为常识，不是实测。相关处一律标 `CODE_REVIEWED` / `NOT_VERIFIED`。
2. **没有 root，没有抓包**。网络清单靠源码调用点 + 局部起服务实测（`ss`），
   没有全系统流量监控。
3. **没有 systemd**。两个 unit 的沙箱选项（`ProtectSystem` 等）没有真实运行验证。
4. **出不了外网**。`google` 翻译后端的真实行为未验证，只验了配置分支与字段。
5. **没有做真 `dpkg -i`**。安装/卸载只能靠读 postinst/prerm/postrm + `dpkg-deb` 结构核对。
6. **自审**。不是第三方审计，没资格出具任何认证结论。

## 七、最终结论（分两层）

- **源码审计结论**：没有发现 P0/P1。认证、令牌隔离、RPM 语义、消息角色边界、请求边界处理
  都有测试覆盖并实测通过。遗留 15 条 P2/P3/P4，其中 F-01、F-04、F-12 建议在下一轮先修。
- **运行时验证结论**：Linux 侧的服务行为已实测（监听、落盘、日志、链路、翻译改写）；
  Windows 侧与 systemd 侧**未验证**，不能声称“已验证”。

→ “没发现高危”不等于“安全”。本项目不提供任何“已审计安全”的保证。
