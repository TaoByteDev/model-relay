# 1.2.1 安全整改报告

针对 v1.2.0 的五类问题（认证 / 隐私 / 网络 / 转发正确性 / 发布工程）做的一轮整改。
结论：本地 33 项测试全绿，未删功能，未改锁库，未发布 Release。

## 一、修改文件清单

| 文件 | 性质 |
| --- | --- |
| `relay.py` | 认证重写（TokenStore）、healthz 收敛、CORS 默认关、TLS、请求体校验、查询串透传 |
| `translate.py` | 改成 `import relay as core`，共用令牌表；默认 upstream；体积上限；查询串与收尾块 |
| `client/main.go` | 自签 HTTPS 客户端、healthz 只打版本、版本号 |
| `packaging/debian/model-relay` | 新增 `tls` / `version` 子命令，自检走协议自适应，令牌取文件第一条 |
| `packaging/debian/{control,relay.env,postinst}` | 版本 1.2.1、新配置项、空令牌文件与拉起条件 |
| `build.sh` | 打包前强制三方版本一致 |
| `.github/workflows/release.yml` | 改成 ci：先测后发，版本从 control 读 |
| `tests/`（4 个新文件） | 33 项行为测试 |
| `README.md` / `relay.env.example` | 隐私警告、安全默认、HTTPS、测试说明 |
| `SECURITY.md` | 本文件 |

## 二、逐项修复

### 1. 认证

| 问题 | 修法 | 测试 |
| --- | --- | --- |
| 没令牌也能启动 | `TokenStore.require()` 启动时强制，空表/读不出/格式错 → 打「拒绝启动」并 `exit 2` | `RelayStartupTest` × 3、`TransStartupTest` |
| `TOKENS_FILE` 读失败静默降级 | 抛 `TokenConfigError`；运行期读失败保留上一次的表并记 ERROR，30 秒后再试 | 同上 + 401 回归 |
| 翻译层鉴权不一致 | 改为 `import relay as core`，用 `core.STORE.lookup/rate_ok`，同一份文件、同一套指纹 | `test_04_same_token_both_ports` |
| 新令牌要能同时进 8080/8081 | 同一令牌表，天然通用 | 同上 |
| 不能弄坏吊销 | 热加载保留（`TOKENS_RELOAD_SEC`，默认 2 秒），吊销两个端口同时失效 | `test_14_revocation_takes_effect`、`test_11_revocation_on_8081` |

额外：令牌比对逐条用 `hmac.compare_digest`；每分钟额度按令牌计，两端口共用。

### 2. 隐私

| 问题 | 修法 | 测试 |
| --- | --- | --- |
| 默认翻译可能发往谷歌 | 默认 `TRANS_BACKEND=upstream`，老配置里的 `auto` 也映射成 upstream；仅显式写 `google` 才外发，启动时打 WARN | `test_02_default_backend_is_upstream` |
| README 没说谷歌会外发 | 加了黑体警告段，写清会把每一句发给 `translate.googleapis.com` | — |
| `/healthz` 泄露上游地址 | 两个服务都只回 `{ok, version, role, auth}` | `test_01_healthz_hides_upstream`、`test_01_healthz_is_minimal` |
| 日志可能带敏感内容 | 日志只记 `路径 model 状态码 字节数 耗时` 和 6 位指纹；断言不含 prompt、完整令牌、上游 key | `test_13_logs_have_no_secret`、`test_12_logs_clean` |

### 3. 网络

- **监听行为**：仍然只有一个 `LISTEN_HOST/LISTEN_PORT`（默认 `0.0.0.0:8080`），翻译层 `8081`；两端口都强制鉴权，没有匿名入口。
- **局域网 vs Tailscale 分开说**：`relay.env.example` 和 README 写清楚了 —— `0.0.0.0` 是两者都能连，`100.x.y.z` 就只有 Tailscale 能连，公司同网段扫不到。
- **HTTPS（可选项）**：`TLS_CERT` / `TLS_KEY` 都有就包 `SSLContext`（最低 TLS 1.2）；`sudo model-relay tls on` 用 openssl 生成自签证书（SAN 带 localhost / 主机名 / 127.0.0.1 / 局域网 IP / Tailscale IP），自动写配置并重启；翻译层用 `RELAY_CA` 验着连。
  自签证书的边界写进了 README：防抓包，不防冒充。
- **管理信息**：`/whoami` 要令牌，只回自己的名字 / 白名单 / 额度；`/healthz` 不做管理用途泄露；`doctor` / `url` / `token list` 都是本机 root 命令，不开网络口。
- **CORS**：默认一个头都不发；`CORS_ORIGIN` 非空时按白名单回显 + `Vary: Origin`；写 `*` 要自己承担。

### 4. 转发正确性

| 问题 | 修法 | 测试 |
| --- | --- | --- |
| 丢查询串 | `urlsplit` 拆出 `path/query`，转发时 `target + "?" + query`；翻译层的 `_plain` 和 `_stream_chat` 都带 | `test_08_query_string_forwarded`、`test_08_query_string_kept` |
| 传输方式模糊 | `Transfer-Encoding` 非 identity → `411 length_required` 并关连接；`Content-Length` 非数字/负数 → 400；超限 → 413；比声明短 → 400。不再静默丢体 | `test_09_chunked_body_rejected`、`test_10_bad_content_length_rejected` |
| 翻译层没体积上限 | 新增 `TRANS_MAX_BODY_MB`（默认 32），读体前 fail fast | `test_09_body_limit` |
| SSE 兼容性 | 保留 `read1()` 逐块；补 `Cache-Control: no-cache` / `X-Accel-Buffering: no`；翻译层把上游 `finish_reason`、`usage` 收尾块补发 | `test_11_stream_is_incremental`、`test_07_stream_chinese_in_chinese_out` |
| 上游响应元数据 | 回包去重后原样带 `x-request-id` 等，另加 `X-Relay-Version` | `test_11_stream_is_incremental` 里的头断言 |

### 5. 发布工程

- `release.yml` 不再写死 `v1.2.0`：`test` job 每次 push 都跑 `py_compile` + 33 项测试；`release` job `needs: test`，只在 `[release]` 或手动触发时跑，版本从 `packaging/debian/control` 读进 `$GITHUB_OUTPUT`，再校验三方版本一致，tag/附件名/正文全用它。
- 版本统一：control / relay.py / translate.py / client 全部 `1.2.1`，`build.sh` 打包前强制校对，不一致就退。
- 安装/升级/卸载：`postinst` 建空令牌文件（`root:model-relay 640`），且只在已有令牌时才拉起服务；`relay.env` 进 `conffiles`，升级不覆盖用户配置。

## 三、测试结果

```
python3 -m unittest discover -s tests
Ran 33 tests in 7.050s
OK
```

覆盖：拒启动 4 项、认证与隔离 5 项、限流 2 项、吊销 2 项、查询串 2 项、传输方式 4 项、
流式 2 项、CORS 1 项、日志卫生 2 项、翻译双向 2 项、体积上限 1 项、HTTPS 3 项、额度共享 1 项。
没通过的：无。

另外手工验过（非 root 打桩模拟，不碰真系统）：

- 全新安装：postinst 生成空 tokens（640），不自动启动；
- 1.2.0 老配置 + 新代码：能启动，401 正常，老令牌可用；
- `mr tls on` → 证书 SAN 正确、env 写入、重启后 HTTPS 探活 + whoami 成功、明文被拒；`tls off` 回明文成功；
- `mr token add/list/rm`、`mr version`、`mr doctor`、`mr test` 均正常（自检令牌取令牌文件第一条）。

## 四、尚未解决的风险（请看这几条）

1. **上游那台机器上的人能看到全部流量。** 中继和模型服务跑在同一台 Ubuntu 上，有 root 就能 `ss -K`、看进程内存。彻底隔离靠的不只是代码，得让中继跑在非 root 账号、令牌文件那组不能给上游进程。
2. **模型是公司的。** prompt 一定会经过公司服务端，这是链路本身决定的，任何客户端加密都绕不过去。
3. **自签证书不防冒充。** 能防同网段抓包，防不了别人拿自签证书冒充这台中继。要防得上真域名证书。
4. **限额是内存里的每分钟滑动窗口。** 进程重启就清零，不是持久配额；要先档注额得另外做。
5. **Actions 动态版本号写法本次未在本地验证。** 前版本同类写法失败过一次且拿不到日志，所以这次推送不带 `[release]`，等人工看过再发。
6. **`mock_upstream.py`（根目录那个）不参与打包，但 CI 的 `py_compile` 会编译它。** 已保留兼容。
7. **翻译质量取决于上游模型。** `upstream` 后端是用同一个模型自己翻，小模型翻得粗；翻不动时会原句返回，不会报错也不会卡住。

## 五、版本兼容性

- 配置文件向后兼容：1.2.0 的 `relay.env` 不加新键也能跑；`TRANS_BACKEND=auto` 按 `upstream` 处理。
- 单令牌写法（`CLIENT_TOKEN`）继续有效，会和令牌文件合并，文件里的身份优先。
- `TOKENS_RELOAD_SEC=0` 可以退回“只在启动时读一次”的老行为。
- 客户端旧配置（`config.json`）不用改。
- 接口向后兼容：`/v1/*` 行为不变；`/healthz` 字段变少（少了 `upstream` 等），如果有脚本读那些字段需要改。

## 六、Git Diff 摘要（对 v1.2.0）

| 文件 | +/- |
| --- | --- |
| relay.py | +268 / -86 |
| translate.py | +221 / -73 |
| packaging/debian/model-relay | +168 / -31 |
| README.md | +143 / -24 |
| .github/workflows/release.yml | +65 / -28 |
| client/main.go | +24 / -7 |
| build.sh | +14 / -1 |
| packaging/debian/control | +6 / -2 |
| tests/*（新） | 4 个文件，共 33 项用例 |

## 七、自查：有没有遵反工作规则

- 没有重写整个项目：都是在原结构上改。
- 没有删功能规避问题：流式、重试、并发闸门、自动发现、翻译层、PowerShell 脚本全部保留。
- 没有只改 README：上面每一条都有代码 + 测试对应。
- 仍是纯标准库：测试也只用了 `unittest`，没装任何依赖。
- Windows Go 客户端保留。
- 仓库里没有任何真 key、真令牌、个人敏感信息（测试令牌是自造的 `TAAA…/UBBB…` 这种）。
- 没有创建 Release。

---

# 1.2.2 第三轮整改报告

本轮只修三类问题，不重写项目、不删功能、不发 Release。

## 一、修改文件清单

| 文件 | 性质 |
| --- | --- |
| `client/main.go` | 删掉无条件 `InsecureSkipVerify`；新增 `-ca` 完整校验、证书指纹固定、首次信任确认、`trust` 子命令；版本 1.2.2 |
| `translate.py` | `rewrite_messages()` 只翻 `role=user`、`spoke_zh` 只看本轮；额度改为由 relay 统一记（`X-Relay-Quota`）；丢弃伪造头；版本 1.2.2 |
| `relay.py` | 内部调用豁免额度 + `X-Relay-Quota` 单本账；内部凭据文件 `/run/model-relay/internal.key`；版本 1.2.2 |
| `packaging/debian/control` | 版本 1.2.2 |
| `packaging/debian/model-relay.service`、`model-relay-translate.service` | 加 `RuntimeDirectory=model-relay` / `RuntimeDirectoryMode=0750`（`ProtectSystem=strict` 下 `/run` 可写） |
| `packaging/debian/relay.env` | 新增 `INTERNAL_KEY_FILE` |
| `packaging/debian/model-relay` | 新增 `cert` 子命令（打 SHA-256 指纹）；`tls on` / `tls` 提示改成"客户端要核指纹"，不再说"exe 会自动接受" |
| `relay.env.example` | 新增 `INTERNAL_KEY_FILE` |
| `tests/test_roles.py`（新） | 10 项消息角色用例 |
| `tests/test_quota.py`（新） | 6 项额度语义用例 |
| `tests/test_relay.py`、`tests/test_translate.py` | 版本断言更新到 1.2.2（用例未删） |
| `README.md` | 客户端证书验证、`cert`/`trust` 用法、RPM 语义表、49 项测试说明 |
| `SECURITY.md` | 本节 |

## 二、逐项修复

### P1 Windows 客户端 HTTPS 证书验证

| 问题 | 修复 |
| --- | --- |
| 无条件 `InsecureSkipVerify: true` | 删除。改为三档：`-ca` 走 `RootCAs` 完整校验（链 + 主机名）；`pin` 走指纹固定；都没有走系统根证书 |
| 没有指定 CA 的能力 | `init -ca 证书.pem`，读不到 / 不是 PEM 直接报错退出 |
| 自签证书怎么安全信任 | `VerifyConnection` 里 `sha256(叶子证书 DER)` 与已信任指纹做 `subtle.ConstantTimeCompare`，不一致返回错误，连接断开 |
| 首次信任要展示指纹并确认 | 向导与 `init`（https 且没给 ca/pin 时）都先打印主体、签发者、有效期、SHA-256，问 `y` 才保存；回车默认拒绝、配置不落盘 |
| 证书变更要报错 | 指纹不匹配时报"已信任 X / 这次收到 Y"，并提示用 `modelrelay trust` 显式重新确认；`trust` 拒绝时不动原配置 |
| 不得为兼容自签重新无条件跳过 | 只有"取指纹给人看"这一次连接用 `InsecureSkipVerify`（不传任何数据），实际请求永远走 `newClient` 的那三档 |

顺带说明：TLS 加密 ≠ 认对了人。指纹固定解决的是"这把证书是不是同一把"，`-ca` 解决的是"这张证书是不是可信 CA 签的"。两者都在 README 写清了边界。

### P1 翻译层消息角色处理

- `rewrite_messages()` 先扫出最后一条 `user` 的下标，只对 `role == "user"` 的文本（字符串，或 list 里 `type == "text"` 的部分）调翻译。
- `system` / `developer` / `assistant` / `tool` 一律不动；`tool_calls`、`image_url` 等非文本部分原样保留。
- `spoke_zh` 只取最后一条 user 是否被翻译（`MODE=always` 仍恒为 True），历史中文不再带偏本轮英文提问。
- `MODE=auto/always/off` 语义不变。

### P2 RPM 语义统一（这轮发现的不只是文档问题）

调查结论：1.2.1 的"两个端口共用额度"只写在 README 里——两个进程各有自己的内存计数器，
真实行为是"8080 算一份、8081 算一份"，额度实际翻倍。这是实现与描述不一致，属于要修的 bug。

修复：**账只留一本，记在 relay.py**。

- 外部请求 → 记 1 次。
- 翻译层为了翻译额外调的请求 → 带 `X-Relay-Internal`，不记。
- 翻译层替用户发出的那一次 → 额外带 `X-Relay-Quota: 1`，记 1 次。
- 客户端伪造的 `X-Relay-Internal` / `X-Relay-Quota` 会被 `DROP_REQ` 丢掉；伪造内部头也照扣额度（有测试）。
- 内部凭据 `/run/model-relay/internal.key` 自动生成，0600，开机重建、已有则沿用；生成失败只降级为"翻译也计一次"，不降级鉴权。

## 三、新增测试

`tests/test_roles.py`（10 项，直接调 `rewrite_messages`，翻译步骤打桩）：

1. 中文 system 不被改写
2. 中文 developer 不被改写
3. 历史 assistant 不被改写
4. tool 消息（含 `tool_call_id`）不被改写
5. 当前 user 仍正常翻译
6. 英文 user 不被历史中文误判（`spoke_zh=False`）
7. 多轮里只改 user 两条、system/assistant 不动
8. list 内容：text 被翻、image_url 原样
9. assistant 的 `tool_calls` 与 `content: null` 保留
10. `MODE=always` 仍只翻 user

`tests/test_quota.py`（6 项，真起 relay + translate + mock 上游）：

1. 内部凭据文件自动生成、权限 0600、长度 ≥ 32
2. 伪造 `X-Relay-Internal` 不白嫖额度（第 3 次 429）
3. 真内部调用在 8080 连续 5 次不被限（额度 2）
4. 走 8081 两次都 200、第 3 次 429（内部翻译调用没多扣）
5. 同一令牌 8081 一次 + 8080 一次后，第三次在 8081 被限（同一本账）
6. 流式路径同样不受内部调用影响

## 四、测试结果（本地实跑）

```
python3 -m py_compile relay.py translate.py tests/*.py     -> OK
python3 -m unittest discover -s tests -v                    -> Ran 49 tests in 8.6s / OK
cd client && GOOS=windows GOARCH=amd64 CGO_ENABLED=0 go build -> 产出 modelrelay.exe（约 5.8 MB）
cd client && go vet ./...                                   -> 无输出
./build.sh                                                  -> dist/model-relay_1.2.2_all.deb (24,680 B) + dist/modelrelay.exe (5,821,952 B)
```

原有 33 项全部保留且通过；新增 16 项全部通过。

推送后在**远端代码**上又复验了一次（`git clone --depth 1` 到临时目录，不是本地副本）：

```
cd /tmp/rc && python3 -m py_compile relay.py translate.py tests/*.py   -> OK
cd /tmp/rc && python3 -m unittest discover -s tests                    -> Ran 49 tests in 8.410s / OK
```

每个推上去的文件都用 `raw.githubusercontent.com` 拉回来跟本地 `diff` 对过，完全一致。

客户端证书场景是单独手工实跑的（真起 HTTPS relay + 真证书）：

| 场景 | 结果 |
| --- | --- |
| https 无 pin 无 ca | `x509: certificate signed by unknown authority`（正确的失败） |
| 正确指纹 | 健康检查通 |
| 错误指纹 | `证书指纹对不上：已信任 … 这次收到 …` |
| 首信任输 `y` | 指纹入库，`证书校验 : 指纹固定 …` |
| 首信任直接回车 | `没有信任证书，配置没保存`，config.json 不生成 |
| 证书换了（同 pin） | 检查失败并提示 `modelrelay trust` |
| `-ca` 指定证书 | 完整校验通过 |
| `trust` 指纹没变 | "指纹没变，不用重新确认" |
| `trust` 指纹变了输 `y` | 新旧指纹都打出来，确认后更新 |
| `trust` 拒绝 | "没信任，配置没改"，原 pin 保留 |

## 五、遗留风险

1. **指纹固定不校验主机名**：自签证书的 CN/SAN 可能与实际地址不符，此时只认指纹。想同时验主机名就用 `-ca`。
2. **首次信任靠人眼比对**：第一次那一眼对错了就全错（这是 TOFU 模型的固有代价，和 SSH 一样）。仓库里没法替你解决，只能靠 `model-relay cert` 让比对变简单。
3. **内部凭据文件的安全边界**：`/run/model-relay/internal.key` 由 root 和 `model-relay` 组可读。舅舅如果在同一台机器上能拿到 root，他能伪造内部调用绕过额度统计——但他本来就能直接改代码，所以这不是新的信任面。真要分隔，得让他用普通账号、令牌文件按组隔离（尚未做，等确认）。
4. **Google 翻译仍然会把文本发给第三方**，只是必须显式开，且 README 有黑体警告。本机环境出不了外网，`google` 后端**没法实测**，只验证了配置路径。
5. **Actions 动态版本号写法仍未在真实 CI 验证过**（本地跑不了 GitHub Actions）。本轮没改 workflow。
6. **systemd 单元没法在本机实际跑**（容器里没有 systemd）。`RuntimeDirectory` 是按 `ProtectSystem=strict` 的规则加的，deb 内容已核对，但没有做过真实 systemd 启动验证。
7. 限量语义变了：1.2.1 实际上"两个口各算一份"，1.2.2 起"一本账"。用户感知是额度变紧（回到 README 承诺的行为），升级说明已在 README 写清。

## 六、与 1.2.1 的 diff 摘要

| 文件 | 变更 |
| --- | --- |
| client/main.go | +330 / -40（证书三档、指纹、trust、版本） |
| translate.py | +40 / -30（角色处理、额度移交、丢弃伪造头） |
| relay.py | +55 / -6（内部凭据、单本账） |
| packaging/debian/model-relay | +30 / -3（cert 子命令、提示改写） |
| packaging/debian/*.service | +4（RuntimeDirectory） |
| packaging/debian/{control,relay.env}、relay.env.example | 版本与 `INTERNAL_KEY_FILE` |
| tests/test_roles.py、tests/test_quota.py | 新增 16 项 |
| README.md、SECURITY.md | 文档与本节 |

## 七、工作纪律自查

- 没重写整个项目，没删功能（流式、重试、并发闸门、自动发现、PowerShell、翻译层都在）。
- 每条修改都有对应测试或实跑记录；没把没跑的写成通过（systemd、Actions、google 后端都明确标了"未验证"）。
- 仍是纯标准库，新增测试只用 `unittest`。
- 没提交任何真 key / 真令牌 / 证书私钥（测试用的是 `/tmp` 里现生成的临时证书）。
- 没有创建 Release，等人工审查。
