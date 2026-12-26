#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试用的假上游模型服务（只给 tests/ 用，不参与打包）。

比根目录那个 mock_upstream.py 多三件事，都是测试要断言的：
  * 把收到的 path（含查询串）和请求体记进 MOCK_LOG，好验证查询串有没有被丢掉
  * 识别"翻译请求"（system prompt 里带 translation engine），按方向回固定译文
  * 流式里带一个 finish_reason + usage 的收尾块

环境变量：
  MOCK_PORT  端口（也可用第一个命令行参数）
  MOCK_KEY   要求 relay 带上来的上游 key，空则不限
  MOCK_LOG   请求记录文件（JSONL）
"""

import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("MOCK_PORT") or (sys.argv[1] if len(sys.argv) > 1 else 8000))
KEY = os.environ.get("MOCK_KEY", "")
LOG = os.environ.get("MOCK_LOG", "")
DELAY = float(os.environ.get("MOCK_DELAY", "0.04"))


def _record(entry):
    if not LOG:
        return
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj, extra=None):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Request-Id", "req-mock-1")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        _record({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization", "")})
        if self.path.split("?")[0].endswith("/models"):
            return self._json(200, {"object": "list", "data": [
                {"id": "company-gpt-pro", "object": "model", "owned_by": "corp"},
                {"id": "company-embed-v2", "object": "model", "owned_by": "corp"},
            ]})
        return self._json(404, {"error": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        auth = self.headers.get("Authorization", "")
        _record({"method": "POST", "path": self.path, "auth": auth,
                 "body": raw.decode("utf-8", "ignore")})
        if KEY and auth != "Bearer " + KEY:
            return self._json(401, {"error": {"message": "upstream: bad key"}})
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}

        model = payload.get("model") or "company-gpt-pro"
        msgs = payload.get("messages") or []
        sys_p = ""
        if msgs and msgs[0].get("role") == "system":
            sys_p = msgs[0].get("content") or ""

        if "translation engine" in sys_p.lower():
            if "chinese" in sys_p.lower() and "to english" in sys_p.lower():
                text = "Hello world."
            else:
                text = "这是回答。"
        else:
            text = "This is a reply."

        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("X-Request-Id", "req-mock-1")
            self.end_headers()
            for i, piece in enumerate(text):
                ev = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                      "model": model,
                      "choices": [{"index": 0, "delta": {"content": piece},
                                   "finish_reason": None}]}
                data = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(("%x\r\n" % len(data)).encode() + data + b"\r\n")
                self.wfile.flush()
                time.sleep(DELAY)
            tail = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8}}
            data = ("data: " + json.dumps(tail, ensure_ascii=False) + "\n\n").encode()
            self.wfile.write(("%x\r\n" % len(data)).encode() + data + b"\r\n")
            end = b"data: [DONE]\n\n"
            self.wfile.write(("%x\r\n" % len(end)).encode() + end + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
            return

        return self._json(200, {
            "id": "chatcmpl-mock", "object": "chat.completion", "created": int(time.time()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 20, "total_tokens": 32},
        })


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    srv.daemon_threads = True
    print("mock upstream on 127.0.0.1:%d" % PORT, flush=True)
    srv.serve_forever()
