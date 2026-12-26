#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
translate.py —— 中文进、中文出的翻译代理层（纯标准库）

链路：

    你的 Windows --中文--> translate.py --英文--> relay.py --> 上游模型
   你的 Windows <--中文-- translate.py <--英文-- relay.py <-- 上游模型

它跟 relay.py 是两个进程、两个端口：
    8080  原样转发（模型自己看得懂中文就用这个）
    8081  自动翻译（中文进 -> 翻成英文 -> 给模型 -> 结果翻回中文）

设计要点：
  * 只翻「对话内容」，tools / temperature / 其它参数一律原样透传。
  * 流式也翻：按句子切，翻好一句就吐一句，不让用户干等。
  * 翻译后端默认 upstream —— 用内网那个模型自己翻，文本不出公司。
    google 必须显式打开（TRANS_BACKEND=google），并在 README 里写明
    "开了就等于把用户文本发给第三方"。
  * 鉴权跟 relay.py 完全同一套：同一个令牌文件、同一套吊销、同一套限流。
    令牌在 8080 能过，在 8081 就一定也能过；吊销后两个端口同时失效。

启动：
    TOKENS_FILE=/etc/model-relay/tokens TRANS_BACKEND=upstream python3 translate.py
"""

import http.client
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import relay as core          # 同一份令牌表、同一套鉴权、同一套指纹算法

VERSION = "1.3.0"


def _env(name, default=""):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


RELAY_URL = _env("RELAY_URL", "http://127.0.0.1:8080").rstrip("/")
RELAY_CA = _env("RELAY_CA")          # relay 开了 HTTPS 且用自签证书时，把证书指过来
RELAY_INSECURE = _env("RELAY_INSECURE", "0") == "1"
# 兼容老配置：这两个只用于"没有 TOKENS_FILE 时"给 relay 转发用
CLIENT_TOKEN = _env("CLIENT_TOKEN")
LISTEN_HOST = _env("TRANS_LISTEN", _env("LISTEN_HOST", "0.0.0.0"))
LISTEN_PORT = int(_env("TRANS_PORT", "8081"))
# upstream（默认，文本不出内网） | google（显式开，文本会发给第三方） | none
_backend_raw = _env("TRANS_BACKEND", "upstream").lower()
BACKEND = {"auto": "upstream"}.get(_backend_raw, _backend_raw)
MODE = _env("TRANS_MODE", "auto").lower()            # auto | always | off
TRANS_MODEL = _env("TRANS_MODEL", "")
TRANS_MAX_BODY = int(_env("TRANS_MAX_BODY_MB", "32")) * 1024 * 1024
CONNECT_TIMEOUT = float(_env("CONNECT_TIMEOUT", "15"))
READ_TIMEOUT = float(_env("READ_TIMEOUT", "600"))
LOG_LEVEL = _env("LOG_LEVEL", "info").lower()
CORS_ORIGIN = _env("CORS_ORIGIN")
# 往 relay 转发时带的"内部调用"标记：让 relay 知道这次不算新的外部请求，
# 不然一次翻译会被扣三四次额度。文件由 relay 启动时生成，本机服务用户可读。
INTERNAL_KEY_FILE = _env("INTERNAL_KEY_FILE", "/run/model-relay/internal.key")
TLS_CERT = _env("TLS_CERT")
TLS_KEY = _env("TLS_KEY")

_u = urlsplit(RELAY_URL)
R_HOST, R_PORT = _u.hostname or "127.0.0.1", _u.port or 80

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailers", "transfer-encoding", "upgrade"}
DROP_REQ = HOP | {"host", "content-length", "accept-encoding", "expect",
                  "x-api-key", "authorization", "x-relay-internal",
                  "x-relay-quota"}
DROP_RESP = HOP | {"content-length", "transfer-encoding"}
_log_lock = threading.Lock()


# ---------------------------------------------------------------- 界面语言
# MR_LANG=zh / zh-CN 用中文；其它（含默认 en）用英文。
# 只翻"人看的文案"，响应结构、字段名、状态码不动。
LANG = _env("MR_LANG", "en").lower()
LANG_EN = not LANG.startswith("zh")

_EN = {
    "google 返回空": "google returned an empty result",
    "upstream 返回空": "upstream returned an empty result",
    "google 熔断中（%ds 后再试）": "google circuit is open (retry in %ds)",
    "翻译失败（%s），这句原样返回：%s":
        "translation failed (%s); returning this sentence unchanged: %s",
    "已显式开启 Google 翻译：用户的文本会发给 translate.googleapis.com（第三方）":
        "Google translation explicitly enabled: user text will be sent to "
        "translate.googleapis.com (a third party)",
    "TRANS_BACKEND=%s 不认识，按 upstream 走":
        "unknown TRANS_BACKEND=%s, falling back to upstream",
    "translate %s 监听 %s:%d  mode=%s backend=%s":
        "translate %s listening on %s:%d  mode=%s backend=%s",
    "Content-Length 不能为负": "Content-Length must not be negative",
    "Content-Length 不是数字": "Content-Length is not a number",
    "请求体比 Content-Length 短": "request body is shorter than Content-Length",
    "请求体超过 %d MB": "request body exceeds %d MB",
    "不支持 %s 请求体，请带 Content-Length 发送":
        "unsupported request body (%s); send it with Content-Length",
    "token 不对": "invalid token",
    "只转发 /v1/*": "only /v1/* is proxied",
    "回包改写失败: %s": "response rewrite failed: %s",
    "转发失败: %s": "forwarding failed: %s",
    "流式转发异常: %s": "stream forwarding error: %s",
    "连不上 relay：%s": "cannot reach relay: %s",
    "relay 返回 %d": "relay returned %d",
    "拒绝启动：%s": "refusing to start: %s",
    "model-relay-translate 拒绝启动：%s": "model-relay-translate refuses to start: %s",
}


def _tpl(pattern):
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
    if not LANG_EN or not isinstance(msg, str) or not msg:
        return msg
    hit = _EN_EXACT.get(msg)
    if hit is not None:
        return hit
    for rx, en in _EN_TPL:
        m = rx.match(msg)
        if not m:
            continue
        args = list(m.groups())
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
    with _log_lock:
        print("%s %-5s %s" % (time.strftime("%H:%M:%S"), level, T(msg)), flush=True)


_ikey = {"v": "", "ts": 0.0}


def internal_key():
    """读 relay 生成的内部标记；读不到就空着（退化成计一次额度，不影响功能）。"""
    now = time.time()
    if now - _ikey["ts"] > 5:
        _ikey["ts"] = now
        try:
            with open(INTERNAL_KEY_FILE, "r", encoding="utf-8") as f:
                _ikey["v"] = f.read().strip()
        except OSError:
            _ikey["v"] = ""
    return _ikey["v"]


# ---------------------------------------------------------------- 语言判断
CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
LATIN = re.compile(r"[A-Za-z]{3,}")


def has_cjk(s):
    return bool(CJK.search(s or ""))


def looks_english(s):
    """中文占比很低、且有成段英文，就算是英文（避免把 "OK" 之类硬翻）"""
    if not s:
        return False
    cjk = len(CJK.findall(s))
    latin = LATIN.findall(s)
    if cjk == 0 and latin:
        return True
    return cjk <= max(1, len(s) // 40) and len(latin) >= 2


# ---------------------------------------------------------------- 翻译后端
def _relay_ctx():
    """relay 开了 HTTPS 时的客户端上下文（自签证书用 RELAY_CA 指过去验）"""
    ctx = ssl.create_default_context(cafile=RELAY_CA or None)
    if RELAY_INSECURE:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http_json(url, body=None, headers=None, timeout=20, method=None, context=None):
    u = urlsplit(url)
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout,
                                       context=context) \
        if u.scheme == "https" else \
        http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        path = u.path + ("?" + u.query if u.query else "")
        conn.request(method or ("POST" if body else "GET"), path, body=body,
                     headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        return r.status, data
    finally:
        try:
            conn.close()
        except Exception:
            pass


_google_down_until = 0.0     # 熔断：google 坏一次就冷却，别让每个请求白等


def trans_google(text, src="zh-CN", dst="en"):
    global _google_down_until
    if time.time() < _google_down_until:
        raise RuntimeError("google 熔断中（%ds 后再试）"
                           % int(_google_down_until - time.time()))
    q = urllib.parse.urlencode({
        "client": "gtx", "sl": src, "tl": dst, "dt": "t", "q": text,
    })
    url = "https://translate.googleapis.com/translate_a/single?" + q
    try:
        st, data = _http_json(url, timeout=6)
    except Exception as e:
        _google_down_until = time.time() + 120
        raise e
    if st != 200:
        _google_down_until = time.time() + 120
        raise RuntimeError("google %d" % st)
    arr = json.loads(data.decode("utf-8", "ignore"))
    out = "".join(seg[0] for seg in arr[0] if seg and seg[0])
    if not out:
        raise RuntimeError("google 返回空")
    return out


def trans_upstream(text, src="zh", dst="en", model=None, token=""):
    """用同一个模型自己翻：内网出不去也能用，代价是多一次调用。

    走的是 relay 的 8080，用的是**这个请求自己的令牌** ——
    所以限流、模型白名单、吊销，全都和用户直接调 8080 时一样。
    """
    if src == "zh":
        sys_p = ("You are a translation engine. Translate the user's text from Chinese "
                 "to English. Output ONLY the translation, no quotes, no explanation.")
    else:
        sys_p = ("You are a translation engine. Translate the user's text from English "
                 "to Chinese (Simplified). Output ONLY the translation, no quotes, "
                 "no explanation.")
    body = json.dumps({
        "model": model or TRANS_MODEL or "gpt-3.5-turbo",
        "temperature": 0,
        "stream": False,
        "messages": [
            {"role": "system", "content": sys_p},
            {"role": "user", "content": text},
        ],
    }).encode()
    headers = {"Content-Type": "application/json",
               "Authorization": "Bearer " + (token or CLIENT_TOKEN or "")}
    k = internal_key()
    if k:
        headers["X-Relay-Internal"] = k
    st, data = _http_json(RELAY_URL + "/v1/chat/completions", body=body,
                          headers=headers, timeout=60,
                          context=_relay_ctx() if _u.scheme == "https" else None)
    if st != 200:
        raise RuntimeError("upstream %d" % st)
    j = json.loads(data.decode("utf-8", "ignore"))
    out = (j.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not out:
        raise RuntimeError("upstream 返回空")
    return out.strip()


def translate(text, src, dst, model=None, token=""):
    if not text or BACKEND == "none":
        return text
    try:
        if BACKEND == "google":
            return trans_google(text, "zh-CN" if src == "zh" else "en",
                                "en" if dst == "en" else "zh-CN")
        return trans_upstream(text, src, dst, model, token)
    except Exception as e:
        log("WARN", "翻译失败（%s），这句原样返回：%s" % (BACKEND, e))
        return text


# ---------------------------------------------------------------- 请求改写
def trans_text_in(text, model, token=""):
    """用户说的话：中文 -> 英文。返回 (译文, 是否真的翻了)"""
    if MODE == "off" or not text:
        return text, False
    if MODE == "auto" and (not has_cjk(text) or looks_english(text)):
        return text, False
    out = translate(text, "zh", "en", model, token)
    return out, (out != text)


def trans_text_out(text, model, spoke_zh=True, token=""):
    """模型说的话：英文 -> 中文。用户说的是英文就别翻，原样回"""
    if MODE == "off" or not text or not spoke_zh:
        return text
    if MODE == "auto" and has_cjk(text):
        return text        # 模型本来就说中文，不用翻
    if MODE == "auto" and not looks_english(text):
        return text
    return translate(text, "en", "zh", model, token)


def rewrite_messages(payload, model, token=""):
    """只翻 role=user 的文本。system / developer / assistant / tool 一律原样保留。

    spoke_zh 只看**本轮**（最后一条 user 消息），不看历史：
    历史里说过中文，不该让这一轮的英文提问被翻回中文。
    工具调用、图片这类非文本内容也不碰。
    """
    msgs = payload.get("messages") or []
    last_user = -1
    for i, m in enumerate(msgs):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = i

    spoke_zh = False
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        did = False
        if isinstance(c, str):
            m["content"], did = trans_text_in(c, model, token)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"], one = trans_text_in(part.get("text", ""), model, token)
                    did = did or one
        if i == last_user:
            spoke_zh = did
    if MODE == "always":
        spoke_zh = True
    return payload, spoke_zh


# ---------------------------------------------------------------- 分句
SENT_END = re.compile(r"(?<=[。！？!?；;\n])|(?<=\. )")


class SentenceBuffer:
    """流式攒句子，够一句就交出去翻译"""

    def __init__(self, limit=140):
        self.buf = ""
        self.limit = limit

    def feed(self, s):
        self.buf += s
        out = []
        while True:
            m = SENT_END.search(self.buf)
            if not m:
                break
            out.append(self.buf[:m.end()])
            self.buf = self.buf[m.end():]
        while len(self.buf) >= self.limit:
            cut = self.buf.rfind(" ", 0, self.limit)
            cut = self.limit if cut <= 0 else cut + 1
            out.append(self.buf[:cut])
            self.buf = self.buf[cut:]
        return out

    def flush(self):
        s, self.buf = self.buf, ""
        return [s] if s.strip() else []


# ---------------------------------------------------------------- 处理器
class Trans(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "trans/" + VERSION
    sys_version = ""
    timeout = 120

    def log_message(self, *a):
        pass

    def log_error(self, *a):
        pass

    def _json(self, code, obj):
        if LANG_EN and isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                err["message"] = T(err["message"])
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(b)
        except OSError:
            self.close_connection = True

    def _cors(self):
        # 与 relay 同一策略：默认不发跨域头，要开就显式写来源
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

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        p = urlsplit(self.path).path
        if p == "/healthz":
            # 不说上游在哪、不说 relay 在哪，只说自己活着
            return self._json(200, {"ok": True, "version": VERSION,
                                    "role": "translate", "auth": "required"})
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    # ---- 鉴权：和 relay.py 用同一份令牌表（含热加载吊销）----
    def _tok(self):
        h = self.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return (self.headers.get("x-api-key") or "").strip()

    def _ok_auth(self):
        ident, tok_fp, raw = core.STORE.lookup(self._tok())
        if ident is None:
            self.ident, self.tok_fp, self.tok_raw = None, "-", ""
            return False
        self.ident, self.tok_fp, self.tok_raw = ident, tok_fp, raw
        return True

    # ---- 请求体：看不懂的传输方式明确拒绝 ----
    def _read_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").strip().lower()
        cl = self.headers.get("Content-Length")
        if te and te != "identity":
            self.close_connection = True
            self._json(411, {"error": {
                "message": "不支持 %s 请求体，请带 Content-Length 发送" % te,
                "type": "length_required"}})
            return None
        if cl is None:
            return b""
        try:
            n = int(cl)
        except ValueError:
            self.close_connection = True
            self._json(400, {"error": {"message": "Content-Length 不是数字"}})
            return None
        if n < 0:
            self.close_connection = True
            self._json(400, {"error": {"message": "Content-Length 不能为负"}})
            return None
        if n > TRANS_MAX_BODY:
            self.close_connection = True
            self._json(413, {"error": {
                "message": "请求体超过 %d MB" % (TRANS_MAX_BODY // 1048576),
                "type": "too_large"}})
            return None
        buf = bytearray()
        while len(buf) < n:
            try:
                piece = self.rfile.read(min(65536, n - len(buf)))
            except (ConnectionError, socket.timeout, OSError):
                self.close_connection = True
                return None
            if not piece:
                break
            buf += piece
        if len(buf) != n:
            self.close_connection = True
            self._json(400, {"error": {"message": "请求体比 Content-Length 短"}})
            return None
        return bytes(buf)

    # ---- 转发 ----
    def _conn(self):
        if _u.scheme == "https":
            ctx = ssl.create_default_context(cafile=RELAY_CA or None)
            if RELAY_INSECURE:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            c = http.client.HTTPSConnection(R_HOST, R_PORT, timeout=CONNECT_TIMEOUT,
                                            context=ctx)
        else:
            c = http.client.HTTPConnection(R_HOST, R_PORT, timeout=CONNECT_TIMEOUT)
        c.connect()
        c.sock.settimeout(READ_TIMEOUT)
        return c

    def _proxy(self, method):
        t0 = time.time()
        split = urlsplit(self.path)
        path, query = split.path, split.query
        if not self._ok_auth():
            if core.ACCESS_LOG:
                log("WARN", "401 %s" % path)
            return self._json(401, {"error": {"message": "token 不对", "type": "auth_error"}})

        # 额度不在这一层记。账只有一本，在 relay.py 里。
        # 这一层替用户发出去的那一次会带 X-Relay-Quota: 1，由 relay 记 1 次；
        # 为了翻译而额外调的那几次不带，所以不会多扣。

        if not (path == "/v1" or path.startswith("/v1/")):
            return self._json(404, {"error": {"message": "只转发 /v1/*"}})

        raw = self._read_body()
        if raw is None:
            return

        payload = None
        spoke_zh = False
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                payload = None

        target = path + ("?" + query if query else "")
        if payload is not None and isinstance(payload, dict):
            model = payload.get("model") or ""
            if "/chat/completions" in path and MODE != "off":
                payload, spoke_zh = rewrite_messages(payload, model, self.tok_raw)
                if payload.get("stream"):
                    return self._stream_chat(payload, model, t0, spoke_zh, target)
            raw = json.dumps(payload, ensure_ascii=False).encode()

        return self._plain(method, target, raw, t0, payload, spoke_zh)

    def _headers(self, quota=False):
        h = {}
        for k, v in self.headers.items():
            if k.lower() in DROP_REQ:
                continue
            h[k] = v
        h["Accept-Encoding"] = "identity"
        # 用请求方自己的令牌往下走：谁用谁的身份，白名单和限流都对得上
        tok = self.tok_raw or CLIENT_TOKEN
        if tok:
            h["Authorization"] = "Bearer " + tok
        k = internal_key()
        if k:
            h["X-Relay-Internal"] = k     # 告诉 relay：这次是本机翻译层转发
        if quota:
            h["X-Relay-Quota"] = "1"      # 但这一发代表用户的一次请求，要记额度
        self._hop = h
        return h

    def _plain(self, method, target, raw, t0, payload, spoke_zh=False):
        conn = None
        try:
            conn = self._conn()
            h = self._headers(quota=True)
            if raw:
                h["Content-Length"] = str(len(raw))
            conn.request(method, target, body=raw if raw else None, headers=h)
            r = conn.getresponse()
            data = r.read()
            st = r.status
            model = (payload or {}).get("model") or ""

            # 非流式：把回包里的 content 翻回中文
            if payload is not None and st == 200 and "/chat/completions" in target:
                try:
                    j = json.loads(data.decode("utf-8", "ignore"))
                    for ch in j.get("choices") or []:
                        msg = ch.get("message") or {}
                        if isinstance(msg.get("content"), str):
                            msg["content"] = trans_text_out(msg["content"], model,
                                                            spoke_zh, self.tok_raw)
                    data = json.dumps(j, ensure_ascii=False).encode()
                except Exception as e:
                    log("WARN", "回包改写失败: %s" % e)

            self.send_response(st)
            seen = set()
            for k, v in r.getheaders():
                lk = k.lower()
                if lk in DROP_RESP or lk in seen:
                    continue
                seen.add(lk)
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Relay-Version", VERSION)
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            log("INFO", "%s %s status=%d %dB %dms(trans)" %
                (method, target.split("?")[0], st, len(data),
                 int((time.time() - t0) * 1000)))
        except Exception as e:
            log("ERROR", "转发失败: %s" % e)
            self._json(502, {"error": {"message": "连不上 relay：%s" % e}})
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    # ---- 流式：按句翻译边吐 ----
    def _stream_chat(self, payload, model, t0, spoke_zh=True, target="/v1/chat/completions"):
        conn = None
        try:
            conn = self._conn()
            raw = json.dumps(payload, ensure_ascii=False).encode()
            h = self._headers(quota=True)
            h["Content-Length"] = str(len(raw))
            conn.request("POST", target, body=raw, headers=h)
            r = conn.getresponse()
            if r.status != 200:
                body = r.read()
                try:
                    obj = json.loads(body.decode("utf-8", "ignore"))
                except Exception:
                    obj = {"error": {"message": "relay 返回 %d" % r.status}}
                return self._json(r.status, obj)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-Relay-Version", VERSION)
            self._cors()
            self.end_headers()

            def raw_ev(ev):
                b = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(("%x\r\n" % len(b)).encode() + b + b"\r\n")
                self.wfile.flush()

            def emit(text, first=False):
                ev = {"id": "chatcmpl-trans", "object": "chat.completion.chunk",
                      "model": model,
                      "choices": [{"index": 0,
                                   "delta": ({"role": "assistant", "content": text}
                                             if first else {"content": text}),
                                   "finish_reason": None}]}
                raw_ev(ev)

            buf = SentenceBuffer()
            emitted = False
            pending = b""
            tail = None          # 上游最后那个带 finish_reason/usage 的块，翻译完再补发
            while True:
                chunk = r.read1(8192)
                if not chunk:
                    break
                pending += chunk
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        continue
                    try:
                        ev = json.loads(data.decode("utf-8", "ignore"))
                    except Exception:
                        continue
                    choice = (ev.get("choices") or [{}])[0]
                    delta = choice.get("delta") or {}
                    piece = delta.get("content") or ""
                    # 工具调用之类不翻，原样透传
                    if delta.get("tool_calls") or delta.get("role") == "tool":
                        raw_ev(ev)
                        continue
                    if choice.get("finish_reason") or ev.get("usage"):
                        tail = ev
                    if not piece:
                        continue
                    for sent in buf.feed(piece):
                        zh = trans_text_out(sent, model, spoke_zh, self.tok_raw)
                        emit(zh, first=not emitted)
                        emitted = True
            for sent in buf.flush():
                zh = trans_text_out(sent, model, spoke_zh, self.tok_raw)
                emit(zh, first=not emitted)
                emitted = True
            # 上游的结束块（finish_reason / usage）不能丢，客户端靠它判断收尾和算 token
            if tail is not None:
                tail = dict(tail)
                if not emitted:
                    tail["choices"] = [{"index": 0,
                                        "delta": {"role": "assistant", "content": ""},
                                        "finish_reason": (tail.get("choices") or [{}])[0]
                                                         .get("finish_reason")}]
                raw_ev(tail)
            done = b"data: [DONE]\n\n"
            self.wfile.write(("%x\r\n" % len(done)).encode() + done + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            log("INFO", "POST %s stream model=%s %dms(trans)"
                % (target.split("?")[0], model or "-",
                   int((time.time() - t0) * 1000)))
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            self.close_connection = True
        except Exception as e:
            log("ERROR", "流式转发异常: %s" % e)
            self.close_connection = True
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass


def main():
    # 没有有效令牌就不许启动，跟 relay.py 一个标准
    try:
        core.STORE.require()
    except core.TokenConfigError as e:
        log("ERROR", "拒绝启动：%s" % e)
        print(T("model-relay-translate 拒绝启动：%s") % e, file=sys.stderr, flush=True)
        raise SystemExit(2)

    if BACKEND not in ("upstream", "google", "none"):
        log("WARN", "TRANS_BACKEND=%s 不认识，按 upstream 走" % BACKEND)
    if BACKEND == "google":
        log("WARN", "已显式开启 Google 翻译：用户的文本会发给 translate.googleapis.com（第三方）")

    srv = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Trans)
    srv.daemon_threads = True
    log("INFO", "translate %s 监听 %s:%d  mode=%s backend=%s"
        % (VERSION, LISTEN_HOST, LISTEN_PORT, MODE, BACKEND))
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
