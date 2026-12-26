# model-relay

**中文** ｜ [English](README.en.md)

把公司内网那台 Ubuntu 上的模型服务，接成你自己的 OpenAI 接口。**装两个包就完事。**

```
┌──────────────────────┐        局域网 / Tailscale        ┌────────────────┐
│ 公司内网 Ubuntu       │ ─────────────────────────────►  │ 你的 Windows    │
│                      │                                  │                │
│ 内网模型服务          │   Ubuntu 装 .deb                  │ 双击 .exe       │
│ 10.x.x.x:8000        │   → 出两个地址 + 一个令牌          │ → 自动扫到       │
│                      │                                  │ → 四项自检       │
│ relay.py（单文件）    │   http://192.168.x.x:8080/v1     │ → 填进客户端     │
│ 真 key 只在这台机器    │   http://<主机名>:8080/v1         │                │
└──────────────────────┘                                  └────────────────┘
```

## 语言 / Language

默认英文（`MR_LANG` 不设就是 `en`）。想用中文就设 `MR_LANG=zh`：

```bash
# Ubuntu：写进 /etc/model-relay/relay.env
MR_LANG=zh
sudo systemctl restart model-relay model-relay-translate

# Windows：设一次当前用户的变量（新开的窗口才生效）
setx MR_LANG zh
```

只影响人看的文案：日志、HTTP 报错、向导提示。API 的字段名、结构、状态码
一个字都不动，两种语言下客户端行为完全一样。

## 下载

到 Releases 下两个文件：

| 文件 | 装在哪 |
| --- | --- |
| `model-relay_1.3.0_all.deb` | 公司那台 Ubuntu |
| `modelrelay.exe` | 你的 Windows |

## Ubuntu：两步

```bash
sudo dpkg -i model-relay_1.3.0_all.deb
sudo model-relay setup
```

`setup` 只问三件事：上游地址、上游 key、允许哪些模型（最后一项可直接回车）。

然后它会打出：

```
=== 装好了，服务已经在跑 ===

这个中继的接入地址：
  局域网   http://192.168.1.23:8080/v1
  远程     http://uncle-pc:8080/v1      （MagicDNS，装了 Tailscale 的机器可直接用主机名）
  远程     http://100.88.12.34:8080/v1  （Tailscale IP）

你的令牌（名字 tao）：
  7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
  指纹 ac2287 —— 以后日志里只有这 6 位，别对不上
```

其他常用命令：

```bash
sudo model-relay url        # 再看一次地址
sudo model-relay token list # 看有哪几把钥匙（只显示指纹，不显示令牌）
sudo model-relay doctor     # 五项链路自查，哪条不通一眼看出来
sudo model-relay test       # 本机三项测试
sudo model-relay status     # 服务状态
sudo model-relay logs       # 实时日志
sudo model-relay off        # 停用
```

## Windows：双击

`modelrelay.exe` 双击就是配对向导：

1. **自动扫局域网**（约 2 秒），扫到就把地址列出来，选一个
2. 扫不到就填远程地址（Tailscale 的主机名，比如 `uncle-pc`，或 `100.88.12.34`）
3. 粘令牌
   （如果中继开了 HTTPS，这一步会先把证书指纹打出来让你对一眼，`y` 才继续）
4. 自动跑四项自检（健康检查 / 模型列表 / 普通对话 / 流式对话）
5. 全绿就把配置存下来，同时写进系统环境变量，并打出这两行：

```
Base URL : http://192.168.1.23:8080/v1
API Key  : 7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
```

复制进 Cherry Studio / ChatBox / Cline / 任何 OpenAI SDK 就行。

命令行也能用：

```powershell
modelrelay.exe check        # 再自检一次
modelrelay.exe show         # 看当前配置
modelrelay.exe trust        # HTTPS 换了证书：重新确认一次指纹
modelrelay.exe init -base 192.168.1.23:8080 -token xxx
modelrelay.exe init -base https://uncle-pc:8080 -token xxx -ca my-ca.pem  # 有真证书就这条
```

## 两种接入方式

| 场景 | 地址 | 说明 |
| --- | --- | --- |
| **同一个局域网**（在家/同一 WiFi） | `http://192.168.x.x:8080/v1` | 自动发现，不用输 IP |
| **远程**（你在学校，机器在公司） | `http://<主机名>:8080/v1` 或 `http://100.x.y.z:8080/v1` | Ubuntu 和 Windows 都装 Tailscale，登同一账号 |

两个入口是**同一个服务**，同时可用。装 deb 时如果发现有 `tailscale0` 网卡，`setup` 会把两个地址都打给你；没装就提示一条安装命令。

Tailscale 是从内网往外拨的，**不用开公网端口、不用改公司防火墙**。

## 说中文就行（翻译层，8081，可选）

8080 是原样透传：你说什么，模型就收到什么。语言不通再开这一层：

```bash
sudo model-relay translate on      # 开
sudo model-relay translate off     # 关
sudo model-relay translate         # 看状态 + 地址
```

开了以后多一个入口 `http://192.168.x.x:8081/v1`：

- 你说**中文** → 先翻成英文问模型 → 模型回英文 → 再翻回中文给你
- 你说**英文** → 原样透传，不折腾
- `tools`、`temperature`、`stream` 照原样传，**只动本轮 user 那条消息的文字**
- system / developer / 历史 assistant / tool 消息一律不动（不改人设、不改工具结果）
- 流式不等最后：按句切断，翻一句吐一句

翻译后端在 `/etc/model-relay/relay.env` 里换：

| TRANS_BACKEND | 说明 |
| --- | --- |
| `upstream` | **默认**。让内网那个模型自己翻，文本一步都不出公司 |
| `google` | 谷歌免费接口，快、不烧模型额度，但要能上外网 |
| `none` | 不翻，只做转发 |

> **隐私：`google` 必须显式打开，开了就等于把用户的原话发给第三方**
> （`translate.googleapis.com`，谷歌会收到你要翻的每一句）。
> 默认的 `upstream` 只在你这套内网链路里转，不往外发。
> 老配置里写 `auto` 的，1.2.1 起按 `upstream` 处理 —— 也就是说升级不会偷偷开始往谷歌发请求。

两个端口**共用同一套令牌**：8080 能过的令牌 8081 也能过，
每分钟额度是同一本账（计在 8080），`token rm` 吊销一次两个端口同时失效（2 秒内生效，不用重启）。

## 接 Claude Code（前置检查先做）

Claude Code 说的是 Anthropic 的 `/v1/messages`，不是 OpenAI 的 `/v1/chat/completions`，中间必须有一层协议转换；而且它干活靠**工具调用**，模型不返回 `tool_calls` 就只能聊天、不能动工具。

先跑一条命令看底子：

```bash
sudo model-relay probe
```

- 打「支持 ✔」→ 这条路能走，转换层做完就能当 agent 用
- 打「没有返回 tool_calls」→ 这个模型接上去也只能聊天

`probe` 会自己从 `/v1/models` 挑第一个模型，发一次带工具的请求，看它会不会回 `tool_calls`。

## 一人一把钥匙（令牌分舱）

每人一个独立令牌，各管各的名字、模型白名单、每分钟次数，谁用超了不影响别人。

```bash
sudo model-relay token add 搭档 company-gpt-pro 60   # 名字 模型白名单(-=全部) 每分钟次数
sudo model-relay token add 舅舅 claude-sonnet-4-5 30
sudo model-relay token list                          # 只看名字+指纹+模型+限额
sudo model-relay token show 搭档                      # 单独看一把
sudo model-relay token rm 搭档                        # 立刻吊销，下一个请求就 401
```

- 令牌文件在 `/etc/model-relay/tokens`，`root:model-relay 640`，服务只读不写
- 日志里令牌只剩 6 位 sha256 指纹，`ACCESS_LOG=off` 时连"谁问了几次"都不记
- `curl -H "Authorization: Bearer <令牌>" http://<地址>/whoami` 只回答持有者自己那一份
- 吊销**不用重启**：令牌文件变了 2 秒内生效（`TOKENS_RELOAD_SEC`），正在跑的请求不受影响
- 服务端不存任何对话内容，进程重启什么都不剩

## 限流怎么算（RPM 语义）

一句话：**RPM = 每个令牌每分钟能发起的「外部请求」次数，两个端口共用同一本账。**

| 你做的事 | 记几次 |
| --- | --- |
| 直接问 8080 | 1 次 |
| 问 8081（中文进） | 1 次（翻译层为翻译额外调的那几次不算） |
| 同一个令牌先问 8080 再问 8081 | 各记 1 次，合计 2 次 |
| 翻译层内部调 8080 | 0 次 |

内部调用靠 `/run/model-relay/internal.key` 认（0600，开机自动重建，已有则沿用）。
这个文件只有服务用户和 root 能读，客户端塞 `X-Relay-Internal` 头伪造不了——
伪造的头会被丢掉，额度照扣（有测试盯着）。

## 安全（1.2.x 整改后的默认值）

**认证**

- **一个有效令牌都没有 → 服务拒绝启动**（退出码 2），不会出现"没配令牌就等于对外开放"
- **令牌文件读不出来 → 同样拒绝启动**。运行期读失败就继续用上一次的表并记 ERROR，绝不降级成不鉴权
- 没令牌的请求一律 401；令牌 48 位十六进制随机生成，比对用 `hmac.compare_digest`
- 8080 和 8081 共用同一份令牌表、同一套限流、同一套吊销
- 额度只有一本账，记在 8080 那边：翻译层为了翻译额外调的那几次不扣用户额度；
  翻译层替用户发出的那一次由它标记、由 8080 记 1 次。两个端口不会各算各的
- Windows 客户端不再无条件跳过证书校验：默认走系统根证书，`-ca` 走完整校验，
  自签用指纹固定（首次要你确认，变了就报错）

**隐私**

- 服务端**不存任何对话内容**，进程重启什么都不剩
- 日志只记 `路径 model 状态码 字节数 耗时`，**不记 prompt**；令牌只剩 6 位指纹；`ACCESS_LOG=off` 时连"谁问了几次"都不记
- `/healthz` 只回答 `{ok, version, role, auth}`，**不暴露上游地址**
- 翻译默认 `upstream`，不外发；谷歌要显式开
- 上游真 key 只存在 Ubuntu 的 `/etc/model-relay/relay.env`（600，root 所有），永远不下发到 Windows

**网络**

- 跨域默认**全关**（一个 CORS 头都不发）。要给浏览器客户端用就写 `CORS_ORIGIN=https://你的前端`，写 `*` 等于全放开
- 监听范围自己定：`LISTEN_HOST=0.0.0.0` 是局域网 + Tailscale 都能连；改成 `100.x.y.z` 就只有 Tailscale 能连，公司同网段的人扫不到
- 只转发 `/v1/*`，其他路径 404；模型白名单，不在名单里 403
- 可选 HTTPS：`sudo model-relay tls on` 生成自签证书（SAN 自动带上本机名、局域网 IP、Tailscale IP），重启后 8080 变 `https://`，翻译层拿着这张证书验着连
- 看不懂的传输方式明确拒绝：chunked 请求体回 411，不再静默丢体
- systemd 单元带最小权限加固（NoNewPrivileges / ProtectSystem=strict / RestrictNamespaces 等）

## HTTPS（可选，一条命令）

```bash
sudo model-relay tls on      # 生成自签证书 + 改配置 + 重启
sudo model-relay tls         # 看状态
sudo model-relay tls off     # 关掉，回明文
```

开了以后地址变成 `https://192.168.x.x:8080/v1`：

- Windows 上的 `modelrelay.exe` **不再自动接受任何证书**：第一次连会把证书指纹打给你，
  你在 Ubuntu 上跑 `sudo model-relay cert` 对一眼，一致才输 `y`；之后每次连接都比对这把指纹，
  指纹一变（比如重跑了 `tls on`）就直接报错，不会静默连上去
- 换了证书以后，在 Windows 上跑一次 `modelrelay trust` 重新确认
- 有条件用真证书（有域名、有 CA）就不用指纹：`modelrelay init -base https://... -ca 你的CA.pem`，
  这条路是按完整证书链 + 主机名校验的，比指纹更严
- `curl` 用 `--cacert <证书>`；浏览器第一次会提示不受信任，手动信任一次即可
- 只想内网用、或者已经走 Tailscale（它自己就是加密的），可以不开

自签证书 + 指纹固定的边界：它防"同一局域网里有人抓包看内容"，也防"有人拿另一张证书冒充这台机器"
（指纹对不上直接断）。但它不是 CA 体系——第一次确认那一眼还是得你亲自对一下。

### 证书指纹怎么看

```bash
sudo model-relay cert        # 打指纹（SHA-256）+ 证书覆盖的地址 + 有效期
sudo model-relay tls         # 状态里也带指纹
```

Windows 端：向导或 `modelrelay trust` 会打同一串，两边对上才继续。

## 排查

| 现象 | 怎么办 |
| --- | --- |
| Windows 扫不到局域网的中继 | 两台不在同一网段；或路由器开了客户端隔离（很多公司 WiFi 会开 AP 隔离）。改成手动填 Ubuntu 上 `ip -4 addr` 查到的地址 |
| `401 令牌不对` | `sudo model-relay token list` 再对一遍指纹，注意别带空格 |
| `502 连不上上游` | 在 Ubuntu 本机 `curl <上游地址>/models` 先验证上游本身通不通 |
| `403 不在白名单` | `sudo model-relay token list` 看那把钥匙的模型列；改 `sudo model-relay token rm 名字` 后重加 |
| `429 太快了` | 该令牌到每分钟限额了，等一分钟，或 `token rm` 后按更大数字重加 |
| 不知道哪一环断了 | `sudo model-relay doctor`，五项逐条打勾，红的那条就是断点 |
| 远程连不上 | `tailscale status` 两台都要 online；公司网封 UDP 就加 `--derp-only` |
| 回复一次性蹦出来 | 中间有多余代理在缓冲。网关已发 `X-Accel-Buffering: no`，前面再套 nginx 的话那里也要 `proxy_buffering off` |

## 从源码构建

```bash
./build.sh          # 出了 dist/modelrelay.exe 和 dist/model-relay_1.3.0_all.deb
```

需要 Go 1.23+ 和 `dpkg-deb`。提交信息里带 `[release]` 推到 main，GitHub Actions 会自动把这两个文件发到 Releases。

## 不用安装包（纯 Python 手动跑）

```bash
UPSTREAM_BASE=http://10.0.0.9:8000/v1 \
UPSTREAM_KEY=sk-xxx \
CLIENT_TOKEN=$(openssl rand -hex 24) \
LISTEN_PORT=8080 \
python3 relay.py
```

`relay.py` 零第三方依赖，`relay.service` 是配套的 systemd 单元，`relay.env.example` 是配置模板。

## 自动化测试

64 项行为测试，纯标准库，不装任何东西：

```bash
python3 -m unittest discover -s tests -v
```

覆盖：无令牌拒启动 / 令牌文件读不出拒启动 / 坏格式拒启动 / 401 / 每令牌白名单 /
每令牌限流互不影响 / 令牌隔离（whoami 只看自己）/ 吊销 2 秒内生效（两个端口同时）/
查询串透传 / chunked 明确 411 / 坏 Content-Length 400 / 流式逐块 + `finish_reason` + `usage` /
跨域默认关 / 日志不含 prompt、令牌、上游 key / HTTPS 握手 / HTTPS 下翻译层带证书验着连。

1.2.2 新增（16 项）：中文 system / developer / 历史 assistant / tool 消息**不被改写**，
当前 user 仍正常翻译，英文提问不被历史中文误判，多轮只动 user，图片和 tool_calls 原样保留；
内部凭据文件自动生成且 0600，伪造 `X-Relay-Internal` 照样扣额度，真内部调用不扣，
走 8081 一次请求只记 1 次，8080 用掉的额度算进 8081（同一本账）。

1.3.0 新增（15 项 Python + 8 项 Go）：`MR_LANG=en|zh` 能切换所有给人看的文案（日志、HTTP 错误消息、
向导提示），两种语言下响应字段和状态码完全一致，字典里没有的句子原样输出；Windows 客户端终于有了
Go 测试（`tr`、`normalizePin`、`normBase`、`baseURL` 和三档 TLS 信任模式，含指纹错配、证书缺失必须拒绝）。

手动玩一下也行：

```bash
python3 tests/mock_upstream.py                                  # 假上游（另一个终端）
UPSTREAM_BASE=http://127.0.0.1:8000/v1 TOKENS_FILE=./tokens \
LISTEN_PORT=18090 python3 relay.py
```

`tokens` 一行一个：`名字 令牌 模型白名单(-=全部) 每分钟次数`。

## 文件说明

```
relay.py                    服务端网关（单文件，零依赖）
translate.py                翻译层（8081，中文进中文出，零依赖）
packaging/debian/           deb 打包物料（control / 维护脚本 / 管理命令）
client/                     Windows 客户端（Go，向导 + 发现 + 自检）
build.sh                    一键出两个包
.github/workflows/release.yml   推 [release] 自动发 Releases
tests/                      行为测试（纯标准库，unittest）
mock_upstream.py            假上游，只用于自测
win/*.ps1                   老的手动配置脚本（现在可以不用了）
```
