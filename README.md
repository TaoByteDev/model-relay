# model-relay

把公司内网那台 Ubuntu 上的模型服务，安全地接到你自己的 Windows 上用。

```
┌─────────────────────┐        ┌──────────────────┐        ┌──────────────┐
│  公司内网 Ubuntu     │        │   Tailscale      │        │  你的 Windows │
│                     │        │  （WireGuard）    │        │              │
│  内网模型服务        │◄──┐    │  加密点对点隧道    │   ┌───►│ Cherry Studio │
│  10.x.x.x:8000      │   │    │  不开公网端口      │   │    │ ChatBox       │
│                     │   │    │  不用改公司防火墙   │   │    │ VS Code+Cline │
│  relay.py ──────────┼───┘    │                  │   │    │ OpenAI SDK    │
│  （本仓库这个文件）   │◄───────┤  100.x.y.z:8080  ├───┘    │              │
│  真 key 只在这台机器  │        │                  │        │  只拿到中转令牌 │
└─────────────────────┘        └──────────────────┘        └──────────────┘
```

三个诉求怎么落的：

| 诉求 | 做法 |
| --- | --- |
| **安全** | 客户端必须带令牌才放行；上游真 key 只存在 Ubuntu 上，不下发；只转发 `/v1/*`；可用模型白名单；日志只记路径/耗时/字节数，**不记 prompt 内容**；链路本身由 Tailscale 的 WireGuard 加密 |
| **可靠** | 流式逐块转发不缓冲；连接层失败自动重试（不重复计费）；上游挂了 1.2 秒内返回 502 而不是卡死；并发有上限；systemd 挂了自动拉起 |
| **轻量** | 单文件、**零第三方依赖**（只用 Python 标准库）、常驻内存十几 MB、不用 pip install |

---

## 开工前一句话

先让舅舅跟公司 IT 报备一句「我会在办公机上跑一个只读写模型接口的小服务，通过公司 VPN 外的私有隧道访问」。
大多数公司对这种内部效率工具没意见，但**报备过和没报备过，出事时是两件事**。

---

## 第一步：Ubuntu 那台（公司内网）

### 1. 装 Tailscale

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up          # 浏览器里登录，用舅舅自己的账号
ip -4 addr show tailscale0 | grep inet     # 记下 100.x.y.z 这个地址
```

Tailscale 是从内网**往外拨**的，公司防火墙不需要开任何入站端口，也不会被当成端口映射。

### 2. 放代码

```bash
sudo mkdir -p /opt/relay && sudo chown $USER /opt/relay
# 把 relay.py 传上去，比如：
scp relay.py 舅舅@那台机器:/opt/relay/
```

### 3. 写配置

```bash
cp relay.env.example /opt/relay/relay.env
nano /opt/relay/relay.env      # 填 UPSTREAM_BASE / UPSTREAM_KEY / CLIENT_TOKEN
chmod 600 /opt/relay/relay.env
```

生成令牌，生成完**抄下来，Windows 那边要用**：

```bash
openssl rand -hex 24
```

建议把 `LISTEN_HOST` 改成 Tailscale 那个 `100.x.y.z`，这样只有走隧道才连得上，公司同网段的人都碰不到。

### 4. 先手动跑通，再上 systemd

```bash
cd /opt/relay
set -a; . ./relay.env; set +a
python3 relay.py
# 另开一个终端：
curl -s http://127.0.0.1:8080/healthz
```

看到 `{"ok": true, ...}` 就成了。Ctrl+C 停掉，换 systemd 常驻：

```bash
sudo useradd -r -s /usr/sbin/nologin relay
sudo chown relay:relay /opt/relay/relay.env
sudo cp relay.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now relay
systemctl status relay --no-pager
journalctl -u relay -f          # 实时看请求日志
```

---

## 第二步：你的 Windows

### 1. 装 Tailscale

官网下 Windows 版，**登录同一个账号**（必须是舅舅账号下的同一 tailnet，或者他邀请你加入）。

```powershell
tailscale status        # 应该能看到那台 Ubuntu，记住它的 100.x.y.z
```

### 2. 配环境变量

```powershell
powershell -ExecutionPolicy Bypass -File .\win\setup-client.ps1 `
    -Server 100.88.12.34 -Token 你抄下来的那串
```

### 3. 自检

```powershell
powershell -ExecutionPolicy Bypass -File .\win\check.ps1 `
    -Server 100.88.12.34 -Token 你抄下来的那串
```

四项全绿就通了。第 4 项会打印首块到达时间——如果所有块几乎同时到，说明中间有东西在做缓冲，去看下面的排查表。

---

## 第三步：接到你常用的客户端

所有支持「自定义 Base URL」的客户端都能用，填两个值就行：

```
Base URL : http://100.88.12.34:8080/v1
API Key  : 你抄下来的那串令牌
```

- **Cherry Studio**：设置 → 模型服务 → 添加 → 类型选 `OpenAI`，填上面两个值，然后手动添加模型名（比如 `company-gpt-pro`），点检查。
- **ChatBox**：设置 → 模型提供方 → `OpenAI API 兼容`，填 Base URL 和 Key。
- **VS Code + Cline / Continue**：Provider 选 `OpenAI Compatible`，Base URL 同上，记得 URL 结尾要带 `/v1`。
- **代码里直接调**（任何 OpenAI SDK 都行）：

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://100.88.12.34:8080/v1",   # 就这一行改了
    api_key="你抄下来的那串令牌",              # 这里的 key 是中转令牌，不是公司的 key
)

for chunk in client.chat.completions.create(
    model="company-gpt-pro",
    messages=[{"role": "user", "content": "你好"}],
    stream=True,
):
    print(chunk.choices[0].delta.content or "", end="", flush=True)
```

---

## 安全清单（照着勾）

- [ ] `CLIENT_TOKEN` 是随机生成的，不是 `123456`
- [ ] `relay.env` 权限 600，只有 relay 用户能读
- [ ] `LISTEN_HOST` 绑在 `100.x.y.z` 上，不是 `0.0.0.0`（除非你确定公司网段是可信的）
- [ ] `ALLOW_MODELS` 写了白名单，不是空的
- [ ] Windows 上从来没出现过公司的真 key，搜一下 `OPENAI_API_KEY` 确认是中转令牌
- [ ] 令牌泄露了会换：改 `relay.env` 里的 `CLIENT_TOKEN` → `systemctl restart relay`
- [ ] 不用了想彻底断：Windows 上 `tailscale down`，或 Ubuntu 上 `systemctl stop relay`

日志长这样，只有元信息，没有你问的内容：

```
09:01:22 INFO  POST /v1/chat/completions model=company-gpt-pro status=200 333B 1ms
```

---

## 排查表

| 现象 | 原因 | 怎么办 |
| --- | --- | --- |
| Windows 上 `curl` 直接超时 | Tailscale 没连上 | `tailscale status` 两边都要 online；公司网如果封 UDP，加 `--derp-only` 走中继 |
| `401 bad token` | 令牌不一致 | 核对 `relay.env` 里的 `CLIENT_TOKEN` 和客户端填的是不是同一串（注意别带空格） |
| `502 连不上上游` | 上游地址错 / 上游没开 / 内网不通 | 在 Ubuntu 本机 `curl $UPSTREAM_BASE/models` 先验证；确认 `UPSTREAM_BASE` 带不带 `/v1` 都能对上 |
| `403 model 不在白名单` | 客户端请求的模型名不在 `ALLOW_MODELS` | 把模型名加进白名单，或先清空白名单试通 |
| `429 并发已满` | 同时请求超过 `MAX_CONCURRENT` | 调大 `MAX_CONCURRENT`，或客户端别开多路并发 |
| 回复要等全部生成完才一次性出现 | 中间有代理在做缓冲 | 网关已经发了 `X-Accel-Buffering: no`；如果你在前面又套了 nginx，那里也要 `proxy_buffering off;` |
| 长文本生成到一半断了 | `READ_TIMEOUT` 太短 | 调大，默认 600 秒够用 |
| 公司机器重启后连不上 | 服务没设开机自启 | `systemctl enable relay` + `tailscale up` 也要开机自启 |

---

## 本地自测（不上真机器也能验）

仓库里带了假上游，可以在这台机器上把整条链路跑通：

```bash
# 终端 1：假的上游模型服务
python3 mock_upstream.py 8001 sk-test-123

# 终端 2：网关指过去
UPSTREAM_BASE=http://127.0.0.1:8001/v1 \
UPSTREAM_KEY=sk-test-123 \
CLIENT_TOKEN=devtoken123 \
LISTEN_PORT=8090 \
python3 relay.py

# 终端 3：验证
curl -s http://127.0.0.1:8090/healthz
curl -s -N -X POST http://127.0.0.1:8090/v1/chat/completions \
  -H "Authorization: Bearer devtoken123" \
  -d '{"model":"company-gpt-pro","stream":true,"messages":[{"role":"user","content":"hi"}]}'
```

流式应该看到字一个一个蹦出来，间隔约 0.12 秒（假上游故意设的节奏）。

---

## 备选方案（Tailscale 装不上时）

1. **Cloudflare Tunnel**：Ubuntu 上跑 `cloudflared`，出站连 Cloudflare，给你一个 https 域名。
   免费、不用装内核模块，但流量过 Cloudflare，且要额外配 Cloudflare Access 加一道鉴权。
2. **frp + 一台便宜 VPS**：`frpc` 在内网，`frps` 在 VPS，Windows 连 VPS。
   完全自控，但要花钱买 VPS，且 VPS 本身要做安全加固。
3. **纯内网（不出公司）**：如果只是想在办公室的机器之间用，直接 `LISTEN_HOST=0.0.0.0` + 公司内网 IP 就行，一个隧道都不用。

---

## 文件说明

```
relay.py            网关本体，单文件零依赖，这是核心
relay.env.example   配置模板，复制成 relay.env 再改
relay.service       systemd 单元，带一组最小权限加固
mock_upstream.py    假上游，只用于本地验证，部署时不用传
win/setup-client.ps1   Windows 一键写环境变量
win/check.ps1          Windows 四项自检（含流式时序检测）
```
