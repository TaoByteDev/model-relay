# 数据流（DATA_FLOW）

**中文** ｜ [English](DATA_FLOW.en.md)

审计版本：1.2.2（远端 main，文档提交前的最新代码）。
本文只描述**代码实际走向**。带 `VERIFIED` 的句子有实测记录（见 `docs/TEST_EVIDENCE.md`），
带 `CODE_REVIEWED` 的来自读代码，未做动态追踪。

## 一、总链路

```
[Windows 客户端 / 任何 OpenAI SDK]
        │  ① 用户原话（可能是中文）
        ▼
  ┌───────────────────┐
  │ 8081 translate.py │  ② 只翻 role=user 的文本（中文→英文）
  └───────────────────┘
        │  ③ 改写后的请求（英文）+ 用户原令牌
        ▼
  ┌───────────────────┐
  │ 8080 relay.py     │  ④ 校验令牌/白名单/额度 → 换上游 key
  └───────────────────┘
        │  ⑤ 原样转发 messages（不存不落盘）
        ▼
  [公司内网模型服务 UPSTREAM_BASE]
        │  ⑥ 模型回复（英文）
        ▼
  relay.py → translate.py ⑦ 只翻 assistant 的输出文本（英文→中文）
        │
        ▼
[Windows 客户端 看到中文]
```

不开翻译层（直连 8080）时，①③⑤ 直接连通，没有 ②⑦ 两步，文本一个字节不改。

## 二、每个节点的具体动作

### ① 用户 → 8081（`translate.py`）

- 入口：`Trans._proxy()`。先 `_ok_auth()` 查令牌表（与 8080 同一份 `relay.py:TokenStore`）。
- 读体：`_read_body()`，上限 `TRANS_MAX_BODY_MB`（默认 32 MB）；`Transfer-Encoding: chunked` 直接 411。
- 改写：`rewrite_messages()`（`translate.py:262`）
  - 只有 `role == "user"` 的文本会进翻译；`content` 是字符串就整段，是 list 就只取 `type == "text"` 的部分。
  - `system` / `developer` / `assistant` / `tool` 一律不动。`tool_calls`、`image_url` 原样保留。
  - `spoke_zh` 只看**最后一条 user** 是否被真翻了，用来决定回程要不要英→中。
- 实测证据（`VERIFIED`）：发一条带中文 system + 中文 user 的请求，上游收到的 body 是
  `"system": "你是审核助手"`（未改） + `"user": "Hello world."`（已翻）。

### ② 翻译调用本身去了哪里

两条路，由 `TRANS_BACKEND` 决定，**默认 `upstream`**：

| 后端 | 翻译请求发往 | 文本是否出公司 | 默认？ |
| --- | --- | --- | --- |
| `upstream` | 同一个内网模型（经 `RELAY_URL` 回 8080） | 不出 | 是（`auto` 也归到这里） |
| `google` | `https://translate.googleapis.com` | **出，给谷歌** | 否，必须显式写 |
| `none` | 不翻 | — | 否 |

`google` 后端在启动时打 WARN（`translate.py:693`）。

### ③ 8081 → 8080

- 用**请求方自己的令牌**向下走（`translate.py:510`），所以白名单、限流、吊销都对得上。
- 额外带两个头：`X-Relay-Internal`（本机内部凭据，来自 `/run/model-relay/internal.key`）和
  `X-Relay-Quota: 1`（告诉 relay「这一发代表用户的一次外部请求，要记额度」）。
- 客户端自带的同名头会被丢掉（`DROP_REQ`，`translate.py:79`），伪造不了。

### ④ relay → 上游

- `_forward()`（`relay.py:561`）：`Authorization` 换成 `UPSTREAM_KEY`（`relay.py:578`），
  并把请求头里除 hop-by-hop / `host` / `authorization` / `x-api-key` / `content-length` / `accept-encoding` 之外的**全部原样转发**。
  → 这意味着客户端自己带的 `Cookie`、`User-Agent`、`X-*` 头也会到上游。属于用户自己的数据流向自己选定的上游，但要知道这件事。
- 不缓存、不写盘、不存对话；进程重启什么都不剩（`CODE_REVIEWED`）。

### ⑤ 上游 → relay → 8081 → 用户

- 非流式：`_plain()` 把 `choices[*].message.content` 翻回中文（`translate.py:539`）。
- 流式：`_stream_chat()` 按句切（`SentenceBuffer`），翻一句吐一句；上游 `tool_calls` 原样透传不翻；
  上游最后的 `finish_reason` / `usage` 块先存着，翻完再补发（`translate.py:640-660`）。

## 三、会落盘的数据

| 数据 | 落在哪 | 权限 | 什么时候 |
| --- | --- | --- | --- |
| 上游地址、上游 key、令牌、TLS 路径 | `/etc/model-relay/relay.env` | 600 root:root | 安装时创建，`setup` 写入 |
| 各人令牌明文 | `/etc/model-relay/tokens` | 640 root:model-relay | `token add` 追加 |
| 自签证书私钥 | `/etc/model-relay/tls/relay.key` | 600 root:model-relay | `tls on` |
| 内部调用凭据 | `/run/model-relay/internal.key`（tmpfs） | 600，目录 750 | 服务启动时生成 |
| 对话内容 | **不落盘** | — | — |
| access 日志（默认关） | journald | — | 只在 `ACCESS_LOG=on` 时，只记路径/model/状态码/字节/耗时/6 位指纹 |
| Windows 配置（含令牌） | `%AppData%\model-relay\config.json` | 600 | 配对成功时 |

## 四、不会发生的事（逐条标明依据）

| 说法 | 依据 | 级别 |
| --- | --- | --- |
| 不上传遥测/统计 | 全仓库无相关代码；出站连接只有上游、可选谷歌、可选 Tailscale 探测 | `CODE_REVIEWED` |
| 不检查更新、不自更新 | 同上，无任何版本端点请求 | `CODE_REVIEWED` |
| 不写注册表启动项、不建计划任务/服务 | 客户端只调 `setx` 写 3 个用户环境变量（`client/main.go:542`），无其他系统调用 | `CODE_REVIEWED` |
| 不读浏览器数据 / SSH 密钥 / 其他软件配置 | 客户端读的文件只有自己的 `config.json` 与用户指定的 `-ca` 证书 | `CODE_REVIEWED` |
| 服务端不存对话 | 无持久化代码路径 | `CODE_REVIEWED` |

> “没有发现”不等于“绝对不存在”。要证明“不存在”需要运行时监控（抓包 + 文件访问追踪），
> 本项目当前**没有**做过这个（见 `docs/SECURITY_AUDIT_REPORT.md` 的“审计限制”）。
