#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
relay.py —— 极简 OpenAI 兼容中继网关（只用 Python 标准库，零第三方依赖）

放在公司内网那台 Ubuntu 上跑，把内网的模型服务安全地转给外面的机器用：

    内网模型服务  <──  relay.py  <──  Tailscale 加密隧道  <──  你的 Windows

设计目标：安全 / 可靠 / 轻量
  * 安全：客户端必须带正确 token 才能过；上游真实 key 只存在这台 Ubuntu 上，
          永远不下发到 Windows；日志只记路径和耗时，不记 prompt 内容。
  * 可靠：流式（SSE）逐块转发不缓冲；连接层失败自动重试；并发有上限，
          上游挂了立刻返回 502/504 而不是把线程拖死。
  * 轻量：单文件，纯标准库，常驻内存十几 MB，不用 pip install 任何东西。

启动示例：
    export UPSTREAM_BASE=http://10.0.0.9:8000/v1
    export UPSTREAM_KEY=sk-公司给你的key
    export CLIENT_TOKEN=$(openssl rand -hex 24)
    python3 relay.py
"""

import hmac
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

VERSION = "1.3.0"


# ---------------------------------------------------------------- 配置读取
def _env(name, default=""):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


UPSTREAM_BASE = _env("UPSTREAM_BASE", "http://127.0.0.1:8000")
UPSTREAM_KEY = _env("UPSTREAM_KEY")
UPSTREAM_INSECURE = _env("UPSTREAM_INSECURE", "0") == "1"

CLIENT_TOKEN = _env("CLIENT_TOKEN")          # 老写法：单个令牌
CLIENT_TOKENS = _env("CLIENT_TOKENS")        # 多令牌：名字:令牌,名字2:令牌2
TOKENS_FILE = _env("TOKENS_FILE")            # 多令牌：一行一个，权限 600
TOKENS_RELOAD_SEC = float(_env("TOKENS_RELOAD_SEC", "2"))   # 0 = 只在启动时读一次
ACCESS_LOG = _env("ACCESS_LOG", "off").lower() in ("1", "on", "yes", "true")
LOG_TOKEN_NAME = _env("LOG_TOKEN_NAME", "0") == "1"
LISTEN_HOST = _env("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(_env("LISTEN_PORT", "8080"))

# 浏览器直连默认不开跨域：要用（NextChat 之类）就把来源写进来，逗号分隔；
# 写 * 就是全放（等于谁都能从浏览器调你，自己看着办）。
CORS_ORIGIN = _env("CORS_ORIGIN")

# 可选 HTTPS：两个都填才生效，证书由 `sudo model-relay tls on` 生成
TLS_CERT = _env("TLS_CERT")
TLS_KEY = _env("TLS_KEY")

# 翻译层从本机回环转发时带的标记文件。RPM 只对外部请求计数，
# 内部这次转发不能再扣用户一次额度。密钥文件只有本机服务用户读得到。
INTERNAL_KEY_FILE = _env("INTERNAL_KEY_FILE", "/run/model-relay/internal.key")
INTERNAL_KEY = ""

ALLOW_MODELS = [m for m in (x.strip() for x in _env("ALLOW_MODELS").split(",")) if m]

MAX_CONCURRENT = max(1, int(_env("MAX_CONCURRENT", "8")))
MAX_BODY = int(_env("MAX_BODY_MB", "32")) * 1024 * 1024
CONNECT_TIMEOUT = float(_env("CONNECT_TIMEOUT", "15"))
READ_TIMEOUT = float(_env("READ_TIMEOUT", "600"))
RETRIES = max(0, int(_env("RETRIES", "2")))
QUEUE_WAIT = float(_env("QUEUE_WAIT", "30"))
LOG_LEVEL = _env("LOG_LEVEL", "info").lower()

_u = urlsplit(UPSTREAM_BASE)
SCHEME = (_u.scheme or "http").lower()
UP_HOST = _u.hostname or "127.0.0.1"
UP_PORT = _u.port or (443 if SCHEME == "https" else 80)
UP_PATH = _u.path.rstrip("/")          # 例如 "/v1"，也可能为空

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade",
}
STRIP_REQUEST = HOP_BY_HOP | {"host", "authorization", "x-api-key",
                              "content-length", "accept-encoding"}
STRIP_RESPONSE = HOP_BY_HOP | {"content-length", "transfer-encoding"}

SEM = threading.BoundedSemaphore(MAX_CONCURRENT)
_log_lock = threading.Lock()


# ---------------------------------------------------------------- 界面语言
# MR_LANG=zh / zh-CN 用中文；其它（含默认 en）用英文。
# 只影响"人看的文案"：日志、提示、HTTP 错误里的 message。
# 响应结构、字段名、状态码一律不动，两种语言下 API 完全一样。
LANG = _env("MR_LANG", "en").lower()
LANG_EN = not LANG.startswith("zh")

# 中文原句 -> 英文。占位符按顺序对应（%s / %d / %r）。
_EN = {
    "读不了 TOKENS_FILE（%s）：%s": "cannot read TOKENS_FILE (%s): %s",
    "TOKENS_FILE 不存在或读不到：%s": "TOKENS_FILE missing or unreadable: %s",
    "TOKENS_FILE 第 %d 行格式不对（要「名字 令牌 模型 每分钟」）":
        'TOKENS_FILE line %d is malformed (need "name token models rpm")',
    "重读令牌失败，继续用上一次的：%s": "reload failed, keeping the previous table: %s",
    "一个令牌都没有。没有令牌就拒绝启动，否则等于对外开放。"
    "先跑 sudo model-relay token add <名字>":
        "no tokens at all. Refusing to start (no tokens = wide open). "
        "Run: sudo model-relay token add <name>",
    "内部调用标记就绪：翻译层转发不重复计入 RPM":
        "internal-call marker ready: translate-layer forwards do not double-count RPM",
    "内部调用标记是空的，翻译层转发会重复计入 RPM":
        "internal-call marker is empty: translate-layer forwards will double-count RPM",
    "内部调用标记建不了（%s）：翻译层转发会重复计入 RPM":
        "cannot create internal-call marker (%s): translate-layer forwards will double-count RPM",
    "token 不对": "invalid token",
    "429 限流 tok=%s": "429 rate limited tok=%s",
    "429 排队超时 model=%s": "429 queue timeout model=%s",
    "这个令牌每分钟次数用完了": "this token has used up its per-minute quota",
    "只转发 /v1/* 路径": "only /v1/* paths are proxied",
    "403 model=%s 不在白名单 tok=%s": "403 model=%s not in allowlist tok=%s",
    "model %s 不在白名单": "model %s is not in this token's allowlist",
    "并发已满，稍后再试": "too many concurrent requests, try later",
    "不支持 %s 请求体，请带 Content-Length 发送":
        "unsupported request body (%s); send it with Content-Length",
    "Content-Length 不是数字": "Content-Length is not a number",
    "Content-Length 不能为负": "Content-Length must not be negative",
    "请求体比 Content-Length 短": "request body is shorter than Content-Length",
    "请求体超过 %d MB": "request body exceeds %d MB",
    "连不上上游模型服务": "cannot reach the upstream model service",
    "502 %s %s upstream 连不上 (%s) %dms":
        "502 %s %s upstream unreachable (%s) %dms",
    "处理请求异常 %r": "request handler crashed: %r",
    "已加载 %d 个令牌（互相隔离，日志只记指纹）":
        "loaded %d token(s) (isolated from each other; log shows fingerprints only)",
    "没有设置 UPSTREAM_KEY —— 只有上游不需要鉴权时才没问题。":
        "UPSTREAM_KEY is not set - fine only if the upstream needs no auth.",
    "只配了 TLS_CERT / TLS_KEY 其中一个，HTTPS 没生效，仍用明文 HTTP":
        "only one of TLS_CERT / TLS_KEY is set: HTTPS is off, still plain HTTP",
    "relay %s 监听 %s:%d（%s） 访问日志=%s":
        "relay %s listening on %s:%d (%s) access-log=%s",
    "收到信号 %s，退出": "got signal %s, exiting",
    "已关闭": "shut down",
    "拒绝启动：%s": "refusing to start: %s",
    "model-relay 拒绝启动：%s": "model-relay refuses to start: %s",
}
_EN_WORDS = {"开": "on", "关": "off"}


def _tpl(pattern):
    """带 %s/%d/%r 的中文模板 -> 匹配正则。"""
    out, i = "", 0
    for m in re.finditer(r"%[sdr]", pattern):
        out += re.escape(pattern[i:m.start()])
        out += r"(-?\d+)" if m.group() == "%d" else r"(.*?)"
        i = m.end()
    return out + re.escape(pattern[i:])


_EN_EXACT = {k: v for k, v in _EN.items() if "%" not in k}
_EN_TPL = [(re.compile("^" + _tpl(k) + "$"), v)
           for k, v in _EN.items() if "%" in k]


def T(msg):
    """英文模式下把一句中文换成英文；认不出来就原样返回（不猜、不乱翻）。"""
    if not LANG_EN or not isinstance(msg, str) or not msg:
        return msg
    hit = _EN_EXACT.get(msg)
    if hit is not None:
        return hit
    for rx, en in _EN_TPL:
        m = rx.match(msg)
        if not m:
            continue
        args = [_EN_WORDS.get(g, g) for g in m.groups()]
        pos = 0

        def sub(mm):
            nonlocal pos
            if pos >= len(args):
                return mm.group()
            v = args[pos]
            pos += 1
            return T(v)
        return re.sub(r"%[sdr]", sub, en)
    return msg


def log(level, msg):
    if LOG_LEVEL == "quiet":
        return
    if LOG_LEVEL == "error" and level != "ERROR":
        return
    line = "%s %-5s %s" % (time.strftime("%H:%M:%S"), level, T(msg))
    with _log_lock:
        print(line, flush=True)


# ---------------------------------------------------------------- 令牌分舱
# 每个令牌是独立的一份身份：自己的名字、自己的模型白名单、自己的每分钟限额。
# 日志里只出现指纹（sha256 前 6 位），看不出是谁、更看不出令牌本身。
#
# 一条硬规则：令牌读不出来 = 拒绝启动 / 拒绝所有受保护请求。
# 绝不允许"读失败 -> 当成没配令牌 -> 谁都能进"这种静默降级。
class TokenConfigError(Exception):
    """令牌配置本身有问题（文件读不了、格式错、一个令牌都没有）。"""


def fp(token):
    return hashlib.sha256((token or "").encode()).hexdigest()[:6]


def _parse_models(s):
    if not s or s.strip() in ("", "-"):
        return None
    return [m for m in (x.strip() for x in s.split(",")) if m] or None


class TokenStore:
    """令牌注册表，relay.py 和 translate.py 共用同一份（同一套鉴权、同一套吊销）。

    文件内容变了就重读（默认 2 秒内生效），所以 token rm 之后不用等重启。
    重读失败时保留上一次可用的表，并发 ERROR —— 不会退回"不鉴权"。
    """

    def __init__(self, path="", reload_sec=2.0):
        self.path = path or ""
        self.reload_sec = max(0.0, reload_sec)
        self._lock = threading.Lock()
        self._rl_lock = threading.Lock()
        self._hits = {}          # 令牌 -> 最近一分钟的时间戳
        self._map = {}
        self._sig = None
        self._loaded = False
        self._next_check = 0.0

    # ---- 读盘 ----
    def _read_file(self):
        if not self.path:
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except OSError as e:
            raise TokenConfigError("读不了 TOKENS_FILE（%s）：%s" % (self.path, e))
        reg = {}
        for no, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 2 or not parts[1]:
                raise TokenConfigError(
                    "TOKENS_FILE 第 %d 行格式不对（要「名字 令牌 模型 每分钟」）" % no)
            reg[parts[1]] = {
                "name": parts[0],
                "models": _parse_models(parts[2]) if len(parts) > 2 else None,
                "rpm": int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0,
            }
        return reg

    def _from_env(self):
        reg = {}

        def add(name, token):
            token = (token or "").strip()
            if token:
                reg[token] = {"name": name, "models": None, "rpm": 0}

        for item in (x.strip() for x in CLIENT_TOKENS.split(",")):
            if not item:
                continue
            if ":" in item:
                n, t = item.split(":", 1)
                add(n, t)
            else:
                add("token", item)
        if CLIENT_TOKEN:
            add("default", CLIENT_TOKEN)
        return reg

    def load(self, force=False):
        now = time.time()
        with self._lock:
            if not force and self._loaded and now < self._next_check:
                return self._map
            self._next_check = now + self.reload_sec
            sig = None
            if self.path:
                try:
                    st = os.stat(self.path)
                    sig = (st.st_mtime, st.st_size)
                except OSError:
                    raise TokenConfigError("TOKENS_FILE 不存在或读不到：%s" % self.path)
            if force or not self._loaded or sig != self._sig:
                fresh = self._read_file()
                for t, info in self._from_env().items():
                    fresh.setdefault(t, info)   # 文件里的身份优先，别被环境变量盖掉
                self._map, self._sig, self._loaded = fresh, sig, True
            return self._map

    def tokens(self):
        """给请求路径用：读失败不降级，继续用上一次的表，30 秒后再试。"""
        try:
            return self.load()
        except TokenConfigError as e:
            log("ERROR", "重读令牌失败，继续用上一次的：%s" % e)
            self._next_check = time.time() + 30
            return self._map

    def require(self):
        """启动时用：读不出来或者一个令牌都没有，就抛错，由调用方拒绝启动。"""
        reg = self.load(force=True)
        if not reg:
            raise TokenConfigError(
                "一个令牌都没有。没有令牌就拒绝启动，否则等于对外开放。"
                "先跑 sudo model-relay token add <名字>")
        return reg

    # ---- 鉴权 ----
    def lookup(self, got):
        """返回 (身份, 指纹, 令牌原文)；不匹配返回 (None, "-", "")。"""
        if not got:
            return None, "-", ""
        for t, info in self.tokens().items():
            if hmac.compare_digest(got, t):
                return info, fp(t), t
        return None, "-", ""

    # ---- 每分钟限额（按令牌各算各的）----
    def rate_ok(self, token, rpm):
        if not rpm:
            return True
        now = time.time()
        with self._rl_lock:
            q = self._hits.setdefault(token, [])
            while q and now - q[0] > 60:
                q.pop(0)
            if len(q) >= rpm:
                return False
            q.append(now)
            return True


STORE = TokenStore(TOKENS_FILE, TOKENS_RELOAD_SEC)


def _ensure_internal_key():
    """准备"内部调用"标记文件。已经有了就沿用（重启不换钥匙）。

    建不出来不算致命：翻译层转发会退化成"计一次额度"，其余照常。
    """
    global INTERNAL_KEY
    if not INTERNAL_KEY_FILE:
        INTERNAL_KEY = ""
        return
    try:
        if not os.path.exists(INTERNAL_KEY_FILE):
            d = os.path.dirname(INTERNAL_KEY_FILE)
            if d:
                os.makedirs(d, mode=0o750, exist_ok=True)
            fd = os.open(INTERNAL_KEY_FILE,
                         os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(os.urandom(32).hex() + "\n")
            try:
                os.chmod(INTERNAL_KEY_FILE, 0o600)
            except OSError:
                pass
        with open(INTERNAL_KEY_FILE, "r", encoding="utf-8") as f:
            INTERNAL_KEY = f.read().strip()
        if INTERNAL_KEY:
            log("INFO", "内部调用标记就绪：翻译层转发不重复计入 RPM")
        else:
            log("WARN", "内部调用标记是空的，翻译层转发会重复计入 RPM")
    except OSError as e:
        INTERNAL_KEY = ""
        log("WARN", "内部调用标记建不了（%s）：翻译层转发会重复计入 RPM" % e)


def load_tokens():
    """兼容老调用：返回 {令牌: 身份}。翻译层也用这个保持同一套令牌。"""
    return STORE.tokens()


def rate_ok(token, rpm):
    """兼容老调用。"""
    return STORE.rate_ok(token, rpm)


# ---------------------------------------------------------------- 处理器
class Relay(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "relay/" + VERSION
    sys_version = ""            # 不暴露 Python 版本
    timeout = 120               # keep-alive 空闲连接上限

    # ---- 静音默认访问日志，改用结构化日志 ----
    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass

    # ---- 小工具 ----
    def _send_json(self, code, obj):
        # 英文模式只翻 error.message 这一句；type 字段、结构、状态码都不动。
        if LANG_EN and isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                err["message"] = T(err["message"])
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def _cors(self):
        # 默认一句跨域头都不发（浏览器发起的三方页面调不动这个网关）。
        # 真要给浏览器客户端用，把来源写进 CORS_ORIGIN，或写 * 自己承担风险。
        if not CORS_ORIGIN:
            return
        if CORS_ORIGIN.strip() == "*":
            self.send_header("Access-Control-Allow-Origin", "*")
        else:
            origin = (self.headers.get("Origin") or "").strip()
            allow = [o.strip() for o in CORS_ORIGIN.split(",") if o.strip()]
            if not origin or origin not in allow:
                return
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers",
                         "Authorization, Content-Type, x-api-key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Max-Age", "600")

    def _client_token(self):
        h = self.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return (self.headers.get("x-api-key") or "").strip()

    ident = None
    tok_fp = "-"
    tok_raw = ""

    def _auth_ok(self):
        """没有有效令牌就一律不放行。空表也放不过。"""
        self.ident, self.tok_fp, self.tok_raw = None, "-", ""
        ident, f, raw = STORE.lookup(self._client_token())
        if ident is None:
            return False
        self.ident, self.tok_fp, self.tok_raw = ident, f, raw
        return True

    def _is_internal(self):
        """本机回环 + 正确标记 = 翻译层的内部转发，只鉴权、不重复计 RPM。"""
        if not INTERNAL_KEY:
            return False
        got = (self.headers.get("X-Relay-Internal") or "").strip()
        if not got or not hmac.compare_digest(got, INTERNAL_KEY):
            return False
        host = self.client_address[0] or ""
        return host == "::1" or host.startswith("127.")

    def _tag(self):
        """日志里显示的身份标签：默认只有指纹，开了 LOG_TOKEN_NAME 才带名字"""
        if self.ident is None:
            return "-"
        if LOG_TOKEN_NAME:
            return "%s/%s" % (self.ident.get("name", "token"), self.tok_fp)
        return self.tok_fp

    def _connect(self):
        if SCHEME == "https":
            ctx = ssl.create_default_context()
            if UPSTREAM_INSECURE:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            conn = http.client.HTTPSConnection(UP_HOST, UP_PORT,
                                               timeout=CONNECT_TIMEOUT, context=ctx)
        else:
            conn = http.client.HTTPConnection(UP_HOST, UP_PORT,
                                              timeout=CONNECT_TIMEOUT)
        conn.connect()
        # 建连用短超时，读响应体用长超时（长文本生成可能好几分钟）
        conn.sock.settimeout(READ_TIMEOUT)
        return conn

    # ---- 入口 ----
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_DELETE(self):
        self._handle("DELETE")

    def _handle(self, method):
        t0 = time.time()
        split = urlsplit(self.path)
        path, query = split.path, split.query

        # 健康检查走特例，方便 systemd / 探活脚本。
        # 只回答"我活着、我是哪一版"，绝不吐上游地址、令牌、配置。
        if path == "/healthz":
            return self._send_json(200, {
                "ok": True, "version": VERSION, "role": "relay",
                "auth": "required",
            })

        if not self._auth_ok():
            if ACCESS_LOG:
                log("WARN", "401 %s %s %s" % (self.client_address[0], method, path))
            return self._send_json(401, {"error": {
                "message": "token 不对", "type": "auth_error"}})

        # 每个令牌自己的每分钟限额，别人用超了不影响你。
        # 翻译层从本机转发的那一次不算新请求：用户只按一次外部请求计。
        internal = self._is_internal()
        # 计数规则（全项目只有这一份账）：
        #   外部请求            -> 记 1 次
        #   翻译层内部调用      -> 不记
        #   翻译层替用户发的那一次 -> 记 1 次（它就代表用户这一次请求）
        # 这样 8080 直连、8081 翻译层，用的是同一个计数器，
        # 不会出现"两个口各算各的、额度翻倍"。
        paid = internal and (self.headers.get("X-Relay-Quota") or "").strip() == "1"
        if self.ident and (not internal or paid) and not rate_ok(self.tok_raw, self.ident.get("rpm") or 0):
            if ACCESS_LOG:
                log("WARN", "429 限流 tok=%s" % self._tag())
            return self._send_json(429, {"error": {
                "message": "这个令牌每分钟次数用完了", "type": "rate_limited"}})

        # 自证：我这个令牌是谁、能碰哪些模型（只回答持有者自己）
        if path == "/whoami":
            me = self.ident or {}
            return self._send_json(200, {
                "token_fp": self._tag(),
                "name": me.get("name", "no-auth"),
                "models": me.get("models") or ALLOW_MODELS or "all",
                "rpm": me.get("rpm") or 0,
                "isolated": True,
                "note": "只能看到自己这一份，别的令牌的名字、白名单、用量都不对外",
            })

        if not (path == "/v1" or path.startswith("/v1/")):
            return self._send_json(404, {"error": {
                "message": "只转发 /v1/* 路径", "type": "not_found"}})

        # ---- 读请求体（传输方式不认就明确拒绝，绝不静默丢体）----
        body = self._read_body()
        if body is None:
            return

        # ---- 取 model（只为日志和白名单，不改内容）----
        model = ""
        if body:
            try:
                parsed = json.loads(body.decode("utf-8", "ignore"))
                if isinstance(parsed, dict):
                    model = parsed.get("model") or ""
            except Exception:
                pass

        allow = (self.ident or {}).get("models") or ALLOW_MODELS
        if allow and model and model not in allow:
            if ACCESS_LOG:
                log("WARN", "403 model=%s 不在白名单 tok=%s" % (model, self._tag()))
            return self._send_json(403, {"error": {
                "message": "model %s 不在白名单" % model, "type": "model_denied"}})

        # ---- 并发闸门 ----
        if not SEM.acquire(timeout=QUEUE_WAIT):
            log("WARN", "429 排队超时 model=%s" % model)
            return self._send_json(429, {"error": {
                "message": "并发已满，稍后再试", "type": "busy"}})
        try:
            self._forward(method, path, query, body, model, t0)
        finally:
            SEM.release()

    # ---- 请求体 ----
    def _read_body(self):
        """读请求体。看不懂的传输方式明确回 411/400，而不是把体丢掉。

        返回 bytes；已经发过错误响应时返回 None（调用方直接结束）。
        """
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        cl = self.headers.get("Content-Length")

        if te and te != "identity":
            # 常见于 curl -T / fetch 流式上传。relay 只吃定长体：
            # 与其静默丢掉请求体让上游收到空 JSON，不如明说。
            self.close_connection = True
            self._send_json(411, {"error": {
                "message": "不支持 %s 请求体，请带 Content-Length 发送" % te,
                "type": "length_required"}})
            return None
        if cl is None:
            return b""
        try:
            n = int(cl)
        except ValueError:
            self.close_connection = True
            self._send_json(400, {"error": {
                "message": "Content-Length 不是数字", "type": "bad_request"}})
            return None
        if n < 0:
            self.close_connection = True
            self._send_json(400, {"error": {
                "message": "Content-Length 不能为负", "type": "bad_request"}})
            return None
        if n > MAX_BODY:
            self.close_connection = True
            self._send_json(413, {"error": {
                "message": "请求体超过 %d MB" % (MAX_BODY // 1048576),
                "type": "too_large"}})
            return None
        if not n:
            return b""
        buf = bytearray()
        try:
            while len(buf) < n:
                piece = self.rfile.read(min(65536, n - len(buf)))
                if not piece:
                    break
                buf += piece
        except (ConnectionError, socket.timeout, OSError):
            self.close_connection = True
            return None
        if len(buf) != n:
            self.close_connection = True
            self._send_json(400, {"error": {
                "message": "请求体比 Content-Length 短", "type": "bad_request"}})
            return None
        return bytes(buf)

    # ---- 真正转发 ----
    def _forward(self, method, path, query, body, model, t0):
        # 拼接上游路径：兼容 UPSTREAM_BASE 已带 /v1 和未带 /v1 两种情况
        if UP_PATH and (path == UP_PATH or path.startswith(UP_PATH + "/")):
            target = path
        else:
            target = UP_PATH + path
        # 查询串必须原样带过去（?api-version= / ?stream_options= 这类都靠它）
        if query:
            target = target + "?" + query

        headers = {}
        for k, v in self.headers.items():
            if k.lower() in STRIP_REQUEST:
                continue
            headers[k] = v
        headers["Accept-Encoding"] = "identity"     # 关掉 gzip，转发更可预测
        if UPSTREAM_KEY:
            headers["Authorization"] = "Bearer " + UPSTREAM_KEY
        if body:
            headers["Content-Length"] = str(len(body))

        resp = None
        last_err = None
        for attempt in range(RETRIES + 1):
            conn = None
            try:
                conn = self._connect()
                conn.request(method, target,
                             body=body if body else None, headers=headers)
                resp = conn.getresponse()
                last_err = None
                break
            except (ConnectionError, socket.timeout, ssl.SSLError,
                    http.client.HTTPException, OSError) as e:
                last_err = e
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                if attempt < RETRIES:
                    time.sleep(0.4 * (2 ** attempt))
                    continue

        if resp is None:
            ms = int((time.time() - t0) * 1000)
            log("ERROR", "502 %s %s upstream 连不上 (%s) %dms"
                % (method, path, last_err, ms))
            return self._send_json(502, {"error": {
                "message": "连不上上游模型服务", "type": "upstream_unreachable"}})

        # ---- 回包 ----
        clen = resp.getheader("Content-Length")
        up_chunked = (resp.getheader("Transfer-Encoding", "") or "").lower() == "chunked"
        use_chunked = up_chunked or clen is None
        ctype = (resp.getheader("Content-Type") or "").lower()

        self.send_response(resp.status)
        seen = set()
        for k, v in resp.getheaders():
            lk = k.lower()
            if lk in STRIP_RESPONSE or lk in seen:
                continue
            seen.add(lk)
            self.send_header(k, v)
        # 上游的 x-request-id / openai-processing-ms / rate-limit-* 都在上面原样带回来了；
        # 这里补两个自己的标记，方便对时间线，不覆盖上游任何东西。
        self.send_header("X-Relay-Version", VERSION)
        if "text/event-stream" in ctype:
            if "cache-control" not in seen:
                self.send_header("Cache-Control", "no-cache")
        self._cors()
        if use_chunked:
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Accel-Buffering", "no")   # 防止前面有 nginx 时被缓冲
        else:
            self.send_header("Content-Length", clen)
        self.end_headers()

        sent = 0
        try:
            while True:
                # 必须用 read1：read(amt) 遇到 chunked 响应会一路读完，
                # 把流式输出吞成一大块，客户端就看不到逐字效果了。
                chunk = resp.read1(8192)
                if not chunk:
                    break
                if use_chunked:
                    self.wfile.write(("%x\r\n" % len(chunk)).encode() + chunk + b"\r\n")
                else:
                    self.wfile.write(chunk)
                self.wfile.flush()
                sent += len(chunk)
            if use_chunked:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            # 客户端中途断开（很常见，用户点了停止），不算错误
            self.close_connection = True
        finally:
            try:
                resp.close()
            except Exception:
                pass

        if ACCESS_LOG:
            ms = int((time.time() - t0) * 1000)
            log("INFO", "%s %s model=%s status=%d %dB %dms tok=%s"
                % (method, path, model or "-", resp.status, sent, ms, self._tag()))


# ---------------------------------------------------------------- 启动
class RelayServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        # 客户端点"停止"、断网这类连接中断是常态，不该刷一屏 traceback
        e = sys.exc_info()[1]
        if isinstance(e, (BrokenPipeError, ConnectionResetError,
                          ConnectionAbortedError, socket.timeout)):
            return
        log("ERROR", "处理请求异常 %r" % (e,))


def main():
    # ---- 没有令牌 / 令牌读不出来：直接拒绝启动，不留"开放中继"的可能 ----
    try:
        reg = STORE.require()
    except TokenConfigError as e:
        log("ERROR", "拒绝启动：%s" % e)
        print(T("model-relay 拒绝启动：%s") % e, file=sys.stderr, flush=True)
        raise SystemExit(2)
    log("INFO", "已加载 %d 个令牌（互相隔离，日志只记指纹）" % len(reg))
    _ensure_internal_key()
    if not UPSTREAM_KEY:
        log("WARN", "没有设置 UPSTREAM_KEY —— 只有上游不需要鉴权时才没问题。")

    httpd = RelayServer((LISTEN_HOST, LISTEN_PORT), Relay)
    httpd.daemon_threads = True

    scheme = "http"
    if TLS_CERT and TLS_KEY:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    elif TLS_CERT or TLS_KEY:
        log("WARN", "只配了 TLS_CERT / TLS_KEY 其中一个，HTTPS 没生效，仍用明文 HTTP")

    def _bye(signum, frame):
        log("INFO", "收到信号 %s，退出" % signum)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)

    log("INFO", "relay %s 监听 %s:%d（%s） 访问日志=%s"
        % (VERSION, LISTEN_HOST, LISTEN_PORT, scheme,
           "开" if ACCESS_LOG else "关"))
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        httpd.server_close()
        log("INFO", "已关闭")


if __name__ == "__main__":
    main()
