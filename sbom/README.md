# SBOM（软件物料清单）

**中文** ｜ [English](README.en.md)

## 文件

- `bom.json` — CycloneDX 1.5 JSON，对应 model-relay **1.2.2**。

## 真实情况

`components` 是**空的**。不是没填，是真的没有第三方组件：

| 部分 | 依赖 |
| --- | --- |
| `relay.py` | 只用 Python 标准库（`http.server`、`ssl`、`json`、`threading`、`socketserver`、`urllib.parse` 等） |
| `translate.py` | 同上，没有 requests、没有 openai SDK |
| `client/main.go` | 只用 Go 标准库（`net/http`、`crypto/tls`、`crypto/sha256`、`encoding/json`、`os/exec` 等），`go.mod` 无 `require` 条目 |
| `tests/` | `unittest` + `http.server` + `ssl` + `subprocess` |
| deb 包 | `Depends: python3 (>= 3.8), adduser, passwd` —— 发行版基础包 |

## 怎么核对

```bash
# Go 侧无外部模块
grep -n "require" client/go.mod         # 无输出
go list -m all                           # 只有 modelrelay 自己

# Python 侧无 import 外部包
python3 - <<'PY'
import ast, pathlib
std = set(__import__('sys').stdlib_module_names)
for f in ['relay.py','translate.py']:
    t = ast.parse(pathlib.Path(f).read_text(encoding='utf-8'))
    mods = {n.module.split('.')[0] if isinstance(n, ast.ImportFrom) else n.names[0].name.split('.')[0]
            for n in ast.walk(t) if isinstance(n, (ast.Import, ast.ImportFrom)) and (n.module if isinstance(n, ast.ImportFrom) else True)}
    print(f, sorted(m for m in mods if m and m not in std))
PY
# 预期两边都输出空列表

# deb 依赖
dpkg-deb -f dist/model-relay_1.2.2_all.deb Depends
```

## 不包含什么

- 不含上游模型服务的组件（那是服务端，不在本项目仓库内）。
- 不含 Tailscale、操作系统、Python 解释器本身。
- 不含已发布的历史二进制（v1.0.0 / v1.1.0 / v1.2.0）的清单。
- 本 BOM 是手工编写并 `json.load` 校验过的，不是用 `cyclonedx-py` 之类工具扫描生成，
  所以 `metadata.tools` 如实写的是“手工编写”。
- 仓库没有 LICENSE 文件，所以不写许可证字段，不默认猜一个。

## 更新方式

版本号变了就改 `bom.json` 里的 `version`、`bom-ref` 和 `serialNumber`（新 UUID），
并在 PR 描述里写一句“SBOM 已同步”。
