# 测试证据（TEST_EVIDENCE）

**中文** ｜ [English](TEST_EVIDENCE.en.md)

记录时间：2026-12-26 13:38~13:40（UTC+8）。代码版本 1.2.2，远端 main。
所有命令都是实际执行过的，输出照抄（长输出只截尾部）。没跑的项在最后单独列。

## 环境

```
$ python3 -V
Python 3.12.11
$ go version
go version go1.23.0 linux/amd64
$ uname -a
Linux ... 6.6.95.bck.4-rc6-amd64 ...
$ id -u
1000        # 非 root
```

构建/测试机器是 Linux 云主机；**没有 Windows、没有 systemd、没有 root、出不了外网**。
这三件事直接决定了哪些项只能做静态审查。

## 1. Python 编译检查

```
$ python3 -m py_compile relay.py translate.py mock_upstream.py tests/*.py
（无输出，退出码 0）
```
`VERIFIED`

## 2. 行为测试（49 项，1.2.2 记录；1.3.0 已增至 64 项，见 docs/TEST_EVIDENCE.en.md）

```
$ python3 -m unittest discover -s tests
----------------------------------------------------------------------
Ran 49 tests in 8.525s

OK
```
`VERIFIED`。分组：认证/拒启动 4、隔离 1、白名单 2、限流 2、吊销 2、查询串 2、传输方式 4、
流式 2、CORS 1、日志卫生 2、翻译双向 2、体积上限 1、HTTPS 3、额度共享 1、
消息角色 10、内部额度 6。

同一套测试在**远端克隆**（`git clone --depth 1`）上也跑了一次：

```
Ran 49 tests in 8.410s
OK
```
→ 证明“仓库里的代码”本身能过，不是本地未提交的改动在过。

1.3.0 重跑：`Ran 64 tests in 10.7s OK`（默认英文），`MR_LANG=zh` 下 `Ran 64 tests in 10.6s OK`。
新增的 15 项在 `tests/test_i18n.py`，原有 49 项一项没删。Go 侧从“无测试文件”变为 8 项 PASS。

## 3. 真实双进程链路（本机起 3 个进程）

端口：mock 上游 19101，relay 19102，translate 19103。
令牌：`TAUDIT1111…`（自造，rpm=0 不限）。`INTERNAL_KEY_FILE` 指到临时目录。

```
$ ss -ltnp | grep 19102
LISTEN 0  5  0.0.0.0:19102  0.0.0.0:*  users:(("python3",pid=11402,fd=5))
$ curl -s http://127.0.0.1:19102/healthz
{"ok": true, "version": "1.2.2", "role": "relay", "auth": "required"}
$ ls -l $TMP/internal.key
-rw------- 1 user user 65 Dec 26 13:38 internal.key
```

→ 监听地址、healthz 最小字段、内部凭据文件 0600 均 `VERIFIED`。

发一条带中文 system + 中文 user 的请求到 8081，看上游倒底收到了什么：

```
$ curl -s -H "Authorization: Bearer TAUDIT…" -H "Content-Type: application/json" \
    -d '{"model":"m","messages":[{"role":"system","content":"你是审核助手"},
        {"role":"user","content":"你好，介绍一下你自己"}]}' \
    http://127.0.0.1:19103/v1/chat/completions
{"id": "chatcmpl-mock", ... "content": "这是回答。" ...}

$ cat mock.jsonl | 逐条打印
0  /v1/models          （空，之前 8080 直连那次）
1  /v1/chat/completions {"model": "m", "temperature": 0, "stream": false,
                         "messages": [{"role": "system", "content": "You are a transl…"}
2  /v1/chat/completions {"model": "m", "messages": [
                         {"role": "system", "content": "你是审核助手"},   ← 未改
                         {"role": "user", "content": "Hello world."}]}   ← 已翻
```

三个结论，全是 `VERIFIED`：

1. 翻译层确实先拿同一个模型做一次内部翻译（第 1 条）；
2. **system 消息没被改写**（第 2 条里还是中文）；
3. **只有 user 消息被翻成英文**（第 2 条）。

## 4. 日志卫生

```
$ tail -3 $TMP/relay.log
INFO  内部调用标记就绲：翻译层转发不重复计入 RPM
INFO  relay 1.2.2 监听 0.0.0.0:19102（http） 访问日志=开
INFO  GET /v1/models model=- status=200 161B 1ms tok=78b3a0
```

→ 开了访问日志也只有路径/状态码/字节/耗时/6 位指纹，没有令牌、没有 prompt。`VERIFIED`。

## 5. Go 客户端

```
$ go vet ./...
（无输出，退出码 0）
$ go test ./...
?  modelrelay  [no test files]
$ GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" .
（成功）  5821952 字节
```

`go test` 的结果是 `NOT_APPLICABLE`——**客户端根本没有 Go 测试文件**，不是“测试通过”。
这是本轮审计如实记录的缺口之一（见审计报告 F-12）。

## 6. 打包与产物

```
$ bash build.sh
dist/modelrelay.exe  5.6M
dist/model-relay_1.2.2_all.deb  28K

$ sha256sum dist/modelrelay.exe dist/model-relay_1.2.2_all.deb
7d8135d0d59a2fe029bc1ed21a02bfff8c09e263902ab5d89803366e6abd20e9  modelrelay.exe
1673178f94d014da576c3bde7e15ddcac81a4a5d52ce7c18a394c82b25704d44  model-relay_1.2.2_all.deb
```

这些哈希是**本次本地构建产物**的，不是已发布文件（本轮没发 Release），也不是签名。

deb 结构：

```
$ dpkg-deb -f dist/model-relay_1.2.2_all.deb Package Version Architecture Depends
Package: model-relay
Version: 1.2.2
Architecture: all
Depends: python3 (>= 3.8), adduser, passwd

$ dpkg-deb -c …  （文件部分）
-rw------- ./etc/model-relay/relay.env
-rw-r--r-- ./lib/systemd/system/model-relay-translate.service
-rw-r--r-- ./lib/systemd/system/model-relay.service
-rw-r--r-- ./opt/model-relay/relay.py
-rw-r--r-- ./opt/model-relay/translate.py
-rwxr-xr-x ./usr/bin/model-relay

$ dpkg-deb -e … （控制部分）
-rwxr-xr-x postinst  -rwxr-xr-x prerm  -rwxr-xr-x postrm  -rwxr-xr-x …
```

→ 包内权限与 `build.sh:51-56` 一致（postinst/prerm/postrm 755，relay.env 600）。`VERIFIED`。

## 7. Secret 扫描

```
$ grep -rInE "sk-[A-Za-z0-9]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|[0-9a-f]{48}" \
    --include="*.py" --include="*.go" --include="*.sh" --include="*.yml" \
    --include="*.md" --include="relay.env*" --include="model-relay" --include="*.ps1" .
./README.md:46:  7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
./README.md:75:API Key  : 7ccd271e9ee3b3845ee1ecb3979ece7c3461cc550642b85d
```

→ 只有两处，都是 README 里的**示例输出**；仓库里没有任何文件引用这串值，
测试令牌全是 `TAAA…/TQ11…/TAUDIT…` 这种自造串。无真实 key、无证书私钥。
但长得像真令牌，容易让人误判（已列入发现项 F-02）。`VERIFIED`

## 8. 本机没验的项（不掩饰）

| 项 | 为何没验 | 影响 |
| --- | --- | --- |
| Windows 干净虚拟机全流程（安装/运行/卸载/注册表/抓包） | 本次执行环境是 Linux 云主机，不能用 Windows VM | `SYSTEM_IMPACT` 里 Windows 那几行只能算 `CODE_REVIEWED` |
| 真实 `dpkg -i` / `apt purge` 回合 | 非 root，且无 systemd | 安装脚本只能读代码 + 验包结构 |
| systemd 单元跑起来 | 同上 | `ProtectSystem` 等加固项未实跑 |
| 抓包（tcpdump/Wireshark） | 需要 root + 真实的两个网段 | 网络清单靠代码 + 局部实测 |
| 局域网 254 地址扇出 | 这是云主机，主动扫生产网段不合适 | `scan()` 只有代码审查 |
| `google` 翻译真实连通 | 本机出不了外网 | 只验证了配置分支 |
| GitHub Actions 真实运行 | 本地跑不了 | workflow 只做了静态审查 |
| Windows 上 `setx` 的注册表落点 | 无 Windows | 写为 `NOT_VERIFIED` |

## 9. 可复现步骤

环境：Linux/Windows 任意，Python 3.8+，Go 1.23+（只编译客户端时需要）。

```bash
git clone https://github.com/TaoByteDev/model-relay && cd model-relay
python3 -m py_compile relay.py translate.py mock_upstream.py tests/*.py
python3 -m unittest discover -s tests -v
bash build.sh
sha256sum dist/*
```

Windows 侧复制：把 `dist/modelrelay.exe` 拷到一台干净虚机，照
`docs/SYSTEM_IMPACT.md` 的“安装前/后/运行中/卸载后”四段自己记一遍。
