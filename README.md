# model-relay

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

## 下载

到 Releases 下两个文件：

| 文件 | 装在哪 |
| --- | --- |
| `model-relay_1.2.0_all.deb` | 公司那台 Ubuntu |
| `modelrelay.exe` | 你的 Windows |

## Ubuntu：两步

```bash
sudo dpkg -i model-relay_1.2.0_all.deb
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
modelrelay.exe init -base 192.168.1.23:8080 -token xxx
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
- `tools`、`temperature`、`stream` 照原样传，只动对话里的文字
- 流式不等最后：按句切断，翻一句吐一句

翻译后端在 `/etc/model-relay/relay.env` 里换：

| TRANS_BACKEND | 说明 |
| --- | --- |
| `google` | 谷歌免费接口，快、不烧模型额度，但要能上外网 |
| `upstream` | 让模型自己翻，纯内网也能用，慢一点、算在模型额度里 |
| `auto` | 默认。先试 google，不通自动换 upstream（失败记 120 秒，不会每个请求都白等超时） |

两个入口共用一个 `CLIENT_TOKEN`，鉴权一样严。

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
- 服务端不存任何对话内容，进程重启什么都不剩

## 安全

- 令牌是必须的，没令牌一律 401；令牌 48 位十六进制随机生成
- 上游真 key 只存在 Ubuntu 的 `/etc/model-relay/relay.env`（权限 600，root 所有）
- 只转发 `/v1/*`，其他路径 404
- 模型白名单，不在名单里 403
- 日志只记 `路径 model 状态码 字节数 耗时`，**不记你问了什么**
- systemd 单元带一整套最小权限加固（NoNewPrivileges / ProtectSystem=strict / RestrictNamespaces 等）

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
./build.sh          # 出了 dist/modelrelay.exe 和 dist/model-relay_1.2.0_all.deb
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

## 本地自测

```bash
python3 mock_upstream.py 8001 sk-test-123                      # 假上游
UPSTREAM_BASE=http://127.0.0.1:8001/v1 UPSTREAM_KEY=sk-test-123 \
CLIENT_TOKEN=dev LISTEN_PORT=18090 python3 relay.py            # 网关
go run ./client init -base 127.0.0.1:18090 -token dev -noenv
go run ./client check
```

## 文件说明

```
relay.py                    服务端网关（单文件，零依赖）
translate.py                翻译层（8081，中文进中文出，零依赖）
packaging/debian/           deb 打包物料（control / 维护脚本 / 管理命令）
client/                     Windows 客户端（Go，向导 + 发现 + 自检）
build.sh                    一键出两个包
.github/workflows/release.yml   推 [release] 自动发 Releases
mock_upstream.py            假上游，只用于自测
win/*.ps1                   老的手动配置脚本（现在可以不用了）
```