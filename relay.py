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
import signal
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

VERSION = "1.2.0"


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
ACCESS_LOG = _env("ACCESS_LOG", "off").lower() in ("1", "on", "yes", "true")
LOG_TOKEN_NAME = _env("LOG_TOKEN_NAME", "0") == "1"
LISTEN_HOST = _env("LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(_env("LISTEN_PORT", "8080"))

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


def log(level, msg):
    if LOG_LEVEL == "quiet":
        return
    if LOG_LEVEL == "error" and level != "ERROR":
        return
    line = "%s %-5s %s" % (time.strftime("%H:%M:%S"), level, msg)
    with _log_lock:
        print(line, flush=True)


# ---------------------------------------------------------------- 令牌分舱
# 每个令牌是独立的一份身份：自己的名字、自己的模型白名单、自己的每分钟限额。
# 日志里只出现指纹（sha256 前 6 位），看不出是谁、更看不出令牌本身。
def fp(token):
    return hashlib.sha256((token or "").encode()).hexdigest()[:6]


def _parse_models(s):
    if not s or s.strip() in ("", "-"):
        return None
    return [m for m in (x.strip() for x in s.split(",")) if m] or None


def load_tokens():
    reg = {}

    def add(name, token, models=None, rpm=0):
        token = (token or "").strip()
        if token:
            reg[token] = {"name": name or "token", "models": models, "rpm": rpm}

    if TOKENS_FILE:
        try:
            with open(TOKENS_FILE, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    parts = line.split()
                    add(parts[0],
                        parts[1] if len(parts) > 1 else "",
                        _parse_models(parts[2]) if len(parts) > 2 else None,
                        int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0)
        except OSError as e:
            log("ERROR", "读不了 TOKENS_FILE（%s）：%s" % (TOKENS_FILE, e))
    for item in (x.strip() for x in CLIENT_TOKENS.split(",")):
        if not item:
            continue
        if ":" in item:
            n, t = item.split(":", 1)
            add(n, t)
        else:
            add("token", item)
    if CLIENT_TOKEN and CLIENT_TOKEN not in reg:   # 别把同一个令牌记两遍
        add("default", CLIENT_TOKEN)
    return reg


TOKENS = load_tokens()
_rl_lock = threading.Lock()
_hits = {}          # 令牌 -> 最近一分钟的时间戳


def rate_ok(token, rpm):
    if not rpm:
        return True
    now = time.time()
    with _rl_lock:
        q = _hits.setdefault(token, [])
        while q and now - q[0] > 60:
            q.pop(0)
        if len(q) >= rpm:
            return False
        q.append(now)
        return True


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
        # 方便浏览器端客户端（NextChat 之类）直连；走 Tailscale 时本来也不对外。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Authorization, Content-Type, x-api-key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _client_token(self):
        h = self.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return (self.headers.get("x-api-key") or "").strip()

    ident = None
    tok_fp = "-"
    tok_raw = ""

    def _auth_ok(self):
        self.ident, self.tok_fp, self.tok_raw = None, "-", ""
        if not TOKENS:
            return True                     # 一个令牌都没配，等于不鉴权
        got = self._client_token()
        for t, info in TOKENS.items():
            if hmac.compare_digest(got, t):
                self.ident, self.tok_fp, self.tok_raw = info, fp(t), t
                return True
        return False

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
        path = urlsplit(self.path).path

        # 健康检查走特例，方便 systemd / 探活脚本
        if path == "/healthz":
            return self._send_json(200, {
                "ok": True, "version": VERSION,
                "upstream": UPSTREAM_BASE, "ts": int(t0),
            })

        if not self._auth_ok():
            if ACCESS_LOG:
                log("WARN", "401 %s %s %s" % (self.client_address[0], method, path))
            return self._send_json(401, {"error": {
                "message": "token 不对", "type": "auth_error"}})

        # 每个令牌自己的每分钟限额，别人用超了不影响你
        if self.ident and not rate_ok(self.tok_raw, self.ident.get("rpm") or 0):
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

        # ---- 读请求体 ----
        body = b""
        n = self.headers.get("Content-Length")
        if n:
            try:
                n = int(n)
            except ValueError:
                n = 0
            if n > MAX_BODY:
                return self._send_json(413, {"error": {
                    "message": "请求体超过 %d MB" % (MAX_BODY // 1048576),
                    "type": "too_large"}})
            try:
                body = self.rfile.read(n) if n else b""
            except (ConnectionError, socket.timeout, OSError):
                self.close_connection = True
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
            self._forward(method, path, body, model, t0)
        finally:
            SEM.release()

    # ---- 真正转发 ----
    def _forward(self, method, path, body, model, t0):
        # 拼接上游路径：兼容 UPSTREAM_BASE 已带 /v1 和未带 /v1 两种情况
        if UP_PATH and (path == UP_PATH or path.startswith(UP_PATH + "/")):
            target = path
        else:
            target = UP_PATH + path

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

        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() in STRIP_RESPONSE:
                continue
            self.send_header(k, v)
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
    if not TOKENS:
        log("WARN", "一个令牌都没配 —— 任何能连到这台机器的人都能白用。"
                   "跑 sudo model-relay token add <名字> 生成一个")
    elif len(TOKENS) > 1:
        log("INFO", "已加载 %d 个令牌（互相隔离，日志只记指纹）" % len(TOKENS))
    if not UPSTREAM_KEY:
        log("WARN", "没有设置 UPSTREAM_KEY —— 只有上游不需要鉴权时才没问题。")

    httpd = RelayServer((LISTEN_HOST, LISTEN_PORT), Relay)
    httpd.daemon_threads = True

    def _bye(signum, frame):
        log("INFO", "收到信号 %s，退出" % signum)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)

    log("INFO", "relay %s 监听 %s:%d  ->  %s   访问日志=%s"
        % (VERSION, LISTEN_HOST, LISTEN_PORT, UPSTREAM_BASE,
           "开" if ACCESS_LOG else "关"))
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        httpd.server_close()
        log("INFO", "已关闭")


if __name__ == "__main__":
    main()
