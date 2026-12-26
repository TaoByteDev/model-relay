# 网络行为清单（NETWORK_BEHAVIOR）

**中文** ｜ [English](NETWORK_BEHAVIOR.en.md)

审计对象：1.2.2。逐条列出代码里存在的外部连接，含目的地址、端口、协议、触发条件、传输内容与关闭方式。
证据一律给源码行号；动态验证过的标 `VERIFIED`，只读代码的标 `CODE_REVIEWED`。

## 一、服务端（Ubuntu，deb 包）

### 1. relay.py 监听 8080

| 项 | 内容 |
| --- | --- |
| 方向 | 入站 |
| 地址 | `LISTEN_HOST:LISTEN_PORT`，默认 `0.0.0.0:8080`（`relay.py:57-58`） |
| 协议 | TCP；配了 `TLS_CERT`+`TLS_KEY` 则是 HTTPS（最低 TLS1.2），否则明文 HTTP |
| 触发 | 服务启动即监听（systemd `model-relay.service`） |
| 认证 | 除 `/healthz` 外全部要令牌；无令牌服务不启动 |
| 关闭 | `sudo model-relay off`，或把 `LISTEN_HOST` 改成 `127.0.0.1` / `100.x.y.z` |
| 证据 | `VERIFIED`：实测 `ss -ltnp` 显示 `LISTEN 0 5 0.0.0.0:19102` |

### 2. relay.py → 上游模型

| 项 | 内容 |
| --- | --- |
| 方向 | 出站 |
| 地址 | `UPSTREAM_BASE`（`relay.py:47`），默认 `http://127.0.0.1:8000`，**由安装者配置** |
| 端口/协议 | 跟随 URL；https 时可选 `UPSTREAM_INSECURE=1` 跳过校验（默认关） |
| 触发 | 每个通过鉴权的 `/v1/*` 请求 |
| 发出 | 原始请求头（除 hop-by-hop/host/authorization/x-api-key/content-length/accept-encoding）+ 请求体 + `Authorization: Bearer <UPSTREAM_KEY>`（`relay.py:578`） |
| 收到 | 上游状态码、头、响应体，原样回给客户端 |
| 是否第三方 | 取决于安装者填的上游；可能是公司内部服务 |
| 关闭 | 停服务；无其他开关 |
| 证据 | `VERIFIED`：mock 上游收到 `/v1/models`、`/v1/chat/completions`（`docs/TEST_EVIDENCE.md` 第 3 组） |

### 3. 翻译层监听 8081（可选）

| 项 | 内容 |
| --- | --- |
| 地址 | `TRANS_LISTEN:TRANS_PORT`，默认 `0.0.0.0:8081`（`translate.py:56-57`） |
| 协议 | TCP / HTTP（翻译层自身不支持 TLS 终止） |
| 触发 | `sudo model-relay translate on` |
| 关闭 | `sudo model-relay translate off` |
| 证据 | `VERIFIED`：`ss -ltnp` 显示 `127.0.0.1:19103`（测试时故意绑回环） |

### 4. 翻译层 → 8080

| 项 | 内容 |
| --- | --- |
| 地址 | `RELAY_URL`，默认 `http://127.0.0.1:8080`（`translate.py:51`） |
| 触发 | 每个 8081 请求（含为翻译额外发的 1~N 次） |
| 发出 | 改写后的对话 + 用户令牌 + 内部凭据头 |
| 关闭 | 关翻译层 |
| 证据 | `VERIFIED`：mock 日志里能看到内部翻译调用与主请求两条 |

### 5. 翻译层 → Google（默认不启用）

| 项 | 内容 |
| --- | --- |
| 地址 | `https://translate.googleapis.com/translate_a/single`（`translate.py:172`），443 |
| 触发 | **仅当** `TRANS_BACKEND=google`，且用户消息被判定为中文 |
| 发出 | 被翻译的整段用户文本（URL query 里的 `q=`），无令牌、无身份标识 |
| 是否第三方 | 是，谷歌 |
| 关闭 | 默认就是关的；`TRANS_BACKEND=upstream` 即不连 |
| 证据 | `CODE_REVIEWED`；本机出不了外网，**未做真实连通验证** |

### 6. `sudo model-relay doctor` → tailscale.com

| 项 | 内容 |
| --- | --- |
| 地址 | `https://tailscale.com`，443（`packaging/debian/model-relay:431`） |
| 触发 | 只有人手动跑 `doctor` 时，且只做一次 GET 头部探测 |
| 发出 | 常规 HTTPS 请求，不带任何用户数据 |
| 关闭 | 不跑 doctor 就不会发生 |
| 证据 | `CODE_REVIEWED`；本机不通所以那一项永远是黄（预期） |

### 7. `lan_ip()` 取本机地址

`ip -4 route get 1.1.1.1`（`packaging/debian/model-relay:50`）只查内核路由表，**不发包**。`CODE_REVIEWED`。

## 二、Windows 客户端（modelrelay.exe）

### 8. 局域网扫描（默认行为，最容易引起误会的项）

| 项 | 内容 |
| --- | --- |
| 方向 | 出站，大量 |
| 目标 | 本机每个非回环、非 link-local IPv4 所在的 **/24 段**，第 1~254 个地址，端口固定 `8080`（`client/main.go:300-343`） |
| 协议 | HTTP GET `http://<ip>:8080/healthz` |
| 触发 | **只有双击启动进入向导时**（`client/main.go:715`）；`init` / `check` / `show` / `trust` 都不扫 |
| 并发/超时 | 128 并发，单请求 450ms 超时 |
| 发出 | 无 cookie、无令牌、无用户数据，只有一个 GET 与默认 User-Agent |
| 收到 | 只读 512 字节，判断是否含 `"ok":true`；不保存 |
| 副作用 | 会在同网段产生 254×N 个 TCP 连接尝试，可能出现在别人防火墙日志里；**可能触碰到不属于你的设备**（只看 `/healthz`，不探其他路径） |
| 关闭 | 不进向导就不会扫；进向导扫不到可以选手动输入 |
| 证据 | `CODE_REVIEWED`（未在真实局域网抓包验证，原因见审计报告“审计限制”） |

### 9. 客户端 → 中继（用户配置的地址）

| 项 | 内容 |
| --- | --- |
| 地址 | `config.json` 里的 `base`，用户填什么就是什么（局域网 IP / Tailscale 主机名 / 域名） |
| 端口 | 默认 8080；`https://` 时按用户写的或 443 |
| 触发 | 配对向导、`check`、以及任何调用它的 SDK |
| 发出 | `/healthz`（无令牌）、`/v1/models`、`/v1/chat/completions`（带 Bearer 令牌与完整对话） |
| 关闭 | 不用就退出；无常驻进程 |
| 证据 | `VERIFIED`：四项自检在本地实跑通过（见 TEST_EVIDENCE 第 5 组） |

### 10. 拉证书指纹（HTTPS 首次信任）

| 项 | 内容 |
| --- | --- |
| 地址 | 同 9 的 host，TLS 握手 |
| 触发 | `https://` 且没有 `ca_file`/`pin` 时（向导、`init`、`trust`） |
| 发出 | 只有 TLS 握手，**不发送任何 HTTP 请求** |
| 校验 | 这一步故意跳过校验只为拿到证书给人看（`client/main.go:147`）；拿到指纹后断开，不留连接 |
| 证据 | `CODE_REVIEWED`；行为已用真证书实测（错误/正确指纹场景） |

### 11. 不存在的连接

无遥测、无崩溃上报、无更新检查、无 GitHub 访问、无广告/统计 SDK。依据：全仓库只 import 标准库，出站调用点共 4 处（扫描、自检、业务请求、拉证书）。`CODE_REVIEWED`。

## 三、项目外部但部署时相关的连接

| 连接 | 谁发起 | 说明 |
| --- | --- | --- |
| Tailscale 控制面/DERP | Tailscale 自己的客户端 | 本项目**不调用** tailscale 命令；中继只绑地址，隧道由用户装的 Tailscale 负责。不想用就不装 |
| GitHub Releases / Actions | 构建者/CI | 只影响打包与下载，不在运行时发生 |

## 四、一句话总结

运行期真正会主动往外连的只有三处：**上游模型**（必选）、**本机 8080**（翻译层用）、
**谷歌翻译**（默认关）；以及客户端向导时的 **局域网 /24 扫描**（只看 8080 的 `/healthz`）。
除此之外没有发现其他出站行为。
