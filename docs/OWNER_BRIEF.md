# 给机器主人看的一页纸（OWNER_BRIEF）

这份不是给使用者看的，是给**那台 Ubuntu 的主人**看的。
他可能是一位很在意安全的工程师。所以这里不推销，只把可验证的事实摊开。

---

## 一句话

比起“把 API key 直接拄给一个小孩”，装这个对他**更安全**：key 不外流，谁用了多少有账，
一条命令就能吊销，不用改密码、不用重启。

不装，现实中就会发生的是：把上游地址和 key 写进外甥的 ChatGPT 客户端，然后无法知道谁在用、用了多少、什么时候该换。

---

## 他大概担心的四件事

| 担心 | 实际怎么做的 | 他能自己验的方式 |
| --- | --- | --- |
| 会不会把我机器搞崩 / 动我现有服务 | 专用系统用户（不能登录、无家目录），不碰防火墙、不改 DNS、不改路由，不装任何第三方依赖 | 看 `dpkg-deb -c` 包内文件清单；看 `postinst` 里每一行 |
| 会不会把我代码 / 密钥偷出去 | 不读家目录（`ProtectHome=true`），不遍历文件系统；上游 key 只在 `/etc/model-relay/relay.env`（600 root），任何响应都不包含它，日志只有 6 位指纹 | `grep -rn "http" relay.py`，全文就几处地址 |
| 会不会在內网开个后门 | 除 `/healthz`（只回 `{ok,version,role,auth}`）所有路径都要 Bearer 令牌；CORS 默认关；可以把监听地址绑成 Tailscale IP，局域网根本访问不到 | 看 `SECURITY.md` 第 1 节；或自己 curl 一个不带令牌的请求 |
| 万一出事怎么撤 | 三条命令：`model-relay off`（停+禁自启）、`apt remove`（留配置）、`apt purge`（连配置令牌证书一起删）；验证：`systemctl status` / `ls /etc/model-relay` / `getent passwd model-relay` | 真的跑一遍，三分钟 |

---

## 三种介入深度，从最轻的开始

### 档一：零安装，前台跑五分钟（推荐先走这档）

```bash
# 只 clone，不装（不 root、不建用户、不写 /etc、不开机自启）
cd /tmp && git clone --depth 1 https://github.com/TaoByteDev/model-relay
cd model-relay

UPSTREAM_BASE=http://10.x.x.x:8000/v1 \
UPSTREAM_KEY=<他的 key> \
CLIENT_TOKEN=$(openssl rand -hex 24) \
LISTEN_PORT=18080 \
python3 relay.py
# Ctrl-C 就没了，机器上什么都不留
```

验证：另开一个窗口 `curl http://127.0.0.1:18080/healthz` 和一次带令牌的 `/v1/models`。
不满意就 `rm -rf /tmp/model-relay`，零残留。

### 档二：装包，但只在你用的时候开

```bash
sudo dpkg -i model-relay_1.3.0_all.deb
sudo model-relay setup      # 填上游、建令牌，不自动开
sudo model-relay off        # 平时关着，要用时再 start
```

`enable` 了但没配令牌前不会启动；`off` 一条命令停服务 + 禁开机自启。

### 档三：如果公司有安全规定

那就拿着这份材料去问，或者直接用公司已有的网关。
**这不是劝退，是提醒别为一个内网端口把自己的职责搞成模糊地带。** 金融行业这一条比技术风险更实际。

---

## 它会动的全部东西

```
一个系统用户 model-relay        nologin、无家目录、无 sudo
/opt/model-relay/              两个 .py（relay.py / translate.py）
/usr/bin/model-relay             一个管理命令
/etc/model-relay/relay.env       600 root
/etc/model-relay/tokens          640 root:model-relay
/lib/systemd/system/*.service    两个 unit（enable 了，全新安装不启动）
/run/model-relay/internal.key    0600，重启重建
```

就这些。不信就 `dpkg-deb -c` 一行行看。

## 它绝不碰的东西

- 防火墙、iptables、ufw、DNS、路由表
- 他的家目录、`/root`、他的项目代码
- 他现有的任何服务端口（撞了先改 `LISTEN_PORT`；`doctor` 会报）
- 公网：默认不映射任何端口，不开 UPnP，不做端口穿透
- 不装 pip 包、不装 npm 包、不拉镜像（纯标准库）

---

## 它做不到的（不吹）

1. 不防御机器 root——他自己就是管理员，能看一切。这条只能靠人。
2. 首次信任自签证书靠指纹比对，第一次对错了就全错。
3. 额度记在内存，重启清零。
4. 翻译失败会 fail-open（原样发上游），只打一条 WARN。
5. deb 包没有 GPG 签名，exe 没有代码签名。真要供应链级信任，得自己从源码构建。
6. 这是**自审**，不是第三方审计。“没发现高危”不等于“安全”。

---

## 他可以自己验的四条命令

```bash
# 1. 包里到底装什么文件（不用装就能看）
dpkg-deb -c model-relay_1.3.0_all.deb

# 2. 代码里到底连哪些地址（预期只有上游 + 可选的 google）
grep -rnE "http://|https://" relay.py translate.py | grep -v "^.*#"

# 3. 跑一遍测试（64 项，纯标准库，不需要装任何东西）
git clone --depth 1 https://github.com/TaoByteDev/model-relay && cd model-relay
python3 -m unittest discover -s tests

# 4. 看它到底会写什么日志（开访问日志跑一条请求，然后看）
```

项目一共三个程序文件（`relay.py` / `translate.py` / `client/main.go`），零第三方依赖，一个工程师一个下午能读完。
这比任何“请相信我”都有用。

---

## 顺着往下读

| 文件 | 内容 |
| --- | --- |
| `TRANSPARENCY.md` / `.en.md` | 不用术语的透明说明，含怎么卸载、怎么查残留 |
| `SECURITY.md` / `.en.md` | 威胁模型、边界、8 条“不保证” |
| `docs/SYSTEM_IMPACT.md` | 逐项列出装前/装后/运行中/卸载后改了什么 |
| `docs/NETWORK_BEHAVIOR.md` | 每一个对外连接的目的地、端口、触发条件 |
| `docs/DATA_FLOW.md` | 一句话从输入到上游，全程落盘的是哪些文件 |
| `docs/SECURITY_AUDIT_REPORT.md` | 20 项检查 + 15 条遗留问题（含行号） |
| `sbom/README.md` | 为什么依赖清单是空的（`components: []`） |
