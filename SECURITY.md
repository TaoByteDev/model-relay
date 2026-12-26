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
