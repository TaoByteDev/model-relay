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
  * 翻译后端可换：google（快、免 key，需要外网）/ upstream（用同一个模型翻，
    内网也能用）/ auto（先 google，失败了自动退回 upstream）。
  * 鉴权跟 relay 用同一个 CLIENT_TOKEN。

启动：
    CLIENT_TOKEN=xxx TRANS_BACKEND=auto python3 translate.py
"""

import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

VERSION = "1.1.0"


def _env(name, default=""):
    v = os.environ.get(name)
    return default if v is None or v.strip() == "" else v.strip()


RELAY_URL = _env("RELAY_URL", "http://127.0.0.1:8080").rstrip("/")
CLIENT_TOKEN = _env("CLIENT_TOKEN")
LISTEN_HOST = _env("TRANS_LISTEN", _env("LISTEN_HOST", "0.0.0.0"))
LISTEN_PORT = int(_env("TRANS_PORT", "8081"))
BACKEND = _env("TRANS_BACKEND", "auto").lower()      # auto | google | upstream | none
MODE = _env("TRANS_MODE", "auto").lower()            # auto | always | off
TRANS_MODEL = _env("TRANS_MODEL", "")
CONNECT_TIMEOUT = float(_env("CONNECT_TIMEOUT", "15"))
READ_TIMEOUT = float(_env("READ_TIMEOUT", "600"))
LOG_LEVEL = _env("LOG_LEVEL", "info").lower()

_u = urlsplit(RELAY_URL)
R_HOST, R_PORT = _u.hostname or "127.0.0.1", _u.port or 80

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
       "te", "trailers", "transfer-encoding", "upgrade"}
_log_lock = threading.Lock()


def log(level, msg):
    if LOG_LEVEL == "quiet":
        return
    if LOG_LEVEL == "error" and level != "ERROR":
        return
    with _log_lock:
        print("%s %-5s %s" % (time.strftime("%H:%M:%S"), level, msg), flush=True)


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
def _http_json(url, body=None, headers=None, timeout=20, method=None):
    u = urlsplit(url)
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout) \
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


def trans_upstream(text, src="zh", dst="en", model=None):
    """用同一个模型自己翻：内网出不去也能用，代价是多一次调用"""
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
               "Authorization": "Bearer " + (CLIENT_TOKEN or "")}
    st, data = _http_json(RELAY_URL + "/v1/chat/completions", body=body,
                          headers=headers, timeout=60)
    if st != 200:
        raise RuntimeError("upstream %d" % st)
    j = json.loads(data.decode("utf-8", "ignore"))
    out = (j.get("choices") or [{}])[0].get("message", {}).get("content", "")
    if not out:
        raise RuntimeError("upstream 返回空")
    return out.strip()


def translate(text, src, dst, model=None):
    if not text or BACKEND == "none":
        return text
    for backend in ([BACKEND] if BACKEND != "auto" else ["google", "upstream"]):
        try:
            if backend == "google":
                return trans_google(text, "zh-CN" if src == "zh" else "en",
                                    "en" if dst == "en" else "zh-CN")
            if backend == "upstream":
                return trans_upstream(text, src, dst, model)
        except Exception as e:
            log("WARN", "翻译后端 %s 失败: %s" % (backend, e))
    return text          # 全挂了就原样返回，别把用户请求打死


# ---------------------------------------------------------------- 请求改写
def trans_text_in(text, model):
    """用户说的话：中文 -> 英文。返回 (译文, 是否真的翻了)"""
    if MODE == "off" or not text:
        return text, False
    if MODE == "auto" and (not has_cjk(text) or looks_english(text)):
        return text, False
    out = translate(text, "zh", "en", model)
    return out, (out != text)


def trans_text_out(text, model, spoke_zh=True):
    """模型说的话：英文 -> 中文。用户说的是英文就别翻，原样回"""
    if MODE == "off" or not text or not spoke_zh:
        return text
    if MODE == "auto" and has_cjk(text):
        return text        # 模型本来就说中文，不用翻
    if MODE == "auto" and not looks_english(text):
        return text
    return translate(text, "en", "zh", model)


def rewrite_messages(payload, model):
    """把用户消息翻成英文；返回这一轮里用户是否说了中文"""
    spoke_zh = False
    for m in payload.get("messages") or []:
        c = m.get("content")
        if isinstance(c, str):
            m["content"], did = trans_text_in(c, model)
            spoke_zh = spoke_zh or did
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "text":
                    part["text"], did = trans_text_in(part.get("text", ""), model)
                    spoke_zh = spoke_zh or did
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
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers",
                         "Authorization, Content-Type, x-api-key")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        p = urlsplit(self.path).path
        if p == "/healthz":
            return self._json(200, {"ok": True, "version": VERSION, "role": "translate",
                                    "mode": MODE, "backend": BACKEND, "relay": RELAY_URL})
        self._proxy("GET")

    def do_POST(self):
        self._proxy("POST")

    # ---- 鉴权 ----
    def _tok(self):
        h = self.headers.get("Authorization", "")
        if h.lower().startswith("bearer "):
            return h[7:].strip()
        return (self.headers.get("x-api-key") or "").strip()

    def _ok_auth(self):
        if not CLIENT_TOKEN:
            return True
        import hmac
        return hmac.compare_digest(self._tok(), CLIENT_TOKEN)

    # ---- 转发 ----
    def _conn(self):
        c = http.client.HTTPConnection(R_HOST, R_PORT, timeout=CONNECT_TIMEOUT)
        c.connect()
        c.sock.settimeout(READ_TIMEOUT)
        return c

    def _proxy(self, method):
        t0 = time.time()
        path = urlsplit(self.path).path
        if not self._ok_auth():
            log("WARN", "401 %s" % path)
            return self._json(401, {"error": {"message": "token 不对", "type": "auth_error"}})
        if not (path == "/v1" or path.startswith("/v1/")):
            return self._json(404, {"error": {"message": "只转发 /v1/*"}})

        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        payload = None
        spoke_zh = False
        if raw:
            try:
                payload = json.loads(raw.decode("utf-8", "ignore"))
            except Exception:
                payload = None

        target = path
        if payload is not None and isinstance(payload, dict):
            model = payload.get("model") or ""
            if "/chat/completions" in path and MODE != "off":
                payload, spoke_zh = rewrite_messages(payload, model)
                if payload.get("stream"):
                    return self._stream_chat(payload, model, t0, spoke_zh)
            raw = json.dumps(payload, ensure_ascii=False).encode()

        return self._plain(method, target, raw, t0, payload, spoke_zh)

    def _headers(self):
        h = {}
        for k, v in self.headers.items():
            if k.lower() in HOP or k.lower() in ("host", "content-length",
                                                 "authorization", "x-api-key",
                                                 "accept-encoding"):
                continue
            h[k] = v
        h["Accept-Encoding"] = "identity"
        if CLIENT_TOKEN:
            h["Authorization"] = "Bearer " + CLIENT_TOKEN
        return h

    def _plain(self, method, target, raw, t0, payload, spoke_zh=False):
        conn = None
        try:
            conn = self._conn()
            h = self._headers()
            if raw:
                h["Content-Length"] = str(len(raw))
            conn.request(method, target, body=raw if raw else None, headers=h)
            r = conn.getresponse()
            data = r.read()
            st = r.status
            ctype = r.getheader("Content-Type", "application/json")

            # 非流式：把回包里的 content 翻回中文
            if payload is not None and st == 200 and "/chat/completions" in target:
                try:
                    j = json.loads(data.decode("utf-8", "ignore"))
                    model = (payload or {}).get("model") or ""
                    for ch in j.get("choices") or []:
                        msg = ch.get("message") or {}
                        if isinstance(msg.get("content"), str):
                            msg["content"] = trans_text_out(msg["content"], model, spoke_zh)
                    data = json.dumps(j, ensure_ascii=False).encode()
                except Exception as e:
                    log("WARN", "回包改写失败: %s" % e)

            self.send_response(st)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self._cors()
            self.end_headers()
            self.wfile.write(data)
            log("INFO", "%s %s status=%d %dB %dms(trans)" %
                (method, target, st, len(data), int((time.time() - t0) * 1000)))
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
    def _stream_chat(self, payload, model, t0, spoke_zh=True):
        conn = None
        try:
            conn = self._conn()
            raw = json.dumps(payload, ensure_ascii=False).encode()
            h = self._headers()
            h["Content-Length"] = str(len(raw))
            conn.request("POST", "/v1/chat/completions", body=raw, headers=h)
            r = conn.getresponse()
            if r.status != 200:
                body = r.read()
                return self._json(r.status, json.loads(body.decode("utf-8", "ignore")))

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Accel-Buffering", "no")
            self._cors()
            self.end_headers()

            def emit(text, first=False):
                ev = {"id": "chatcmpl-trans", "object": "chat.completion.chunk",
                      "model": model,
                      "choices": [{"index": 0,
                                   "delta": ({"role": "assistant", "content": text}
                                             if first else {"content": text}),
                                   "finish_reason": None}]}
                b = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(("%x\r\n" % len(b)).encode() + b + b"\r\n")
                self.wfile.flush()

            buf = SentenceBuffer()
            emitted = False
            pending = b""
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
                    delta = (ev.get("choices") or [{}])[0].get("delta") or {}
                    piece = delta.get("content") or ""
                    # 工具调用之类不翻，原样透传
                    if delta.get("tool_calls") or delta.get("role") == "tool":
                        b = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
                        self.wfile.write(("%x\r\n" % len(b)).encode() + b + b"\r\n")
                        continue
                    if not piece:
                        continue
                    for sent in buf.feed(piece):
                        zh = trans_text_out(sent, model, spoke_zh)
                        emit(zh, first=not emitted)
                        emitted = True
            for sent in buf.flush():
                zh = trans_text_out(sent, model, spoke_zh)
                emit(zh, first=not emitted)
                emitted = True
            done = b"data: [DONE]\n\n"
            self.wfile.write(("%x\r\n" % len(done)).encode() + done + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            log("INFO", "POST /v1/chat/completions stream model=%s %dms(trans)"
                % (model, int((time.time() - t0) * 1000)))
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
    if not CLIENT_TOKEN:
        log("WARN", "没有 CLIENT_TOKEN，等于不鉴权")
    srv = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Trans)
    srv.daemon_threads = True
    log("INFO", "translate %s 监听 %s:%d -> %s  mode=%s backend=%s"
        % (VERSION, LISTEN_HOST, LISTEN_PORT, RELAY_URL, MODE, BACKEND))
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
