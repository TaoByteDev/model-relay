#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mock_upstream.py —— 假的"公司内网模型服务"，只为本地验证 relay.py 用。

模拟三种最关键的场景：
  1) POST /v1/chat/completions  非流式 -> 返回一整块 JSON
  2) POST /v1/chat/completions  stream=true -> 慢慢吐 SSE，用来验证 relay 不缓冲
  3) GET  /v1/models            -> 模型列表
另外用 REQUIRE_KEY 校验 relay 有没有把真实 key 换上去（relay 不带 key 就 401）。

跑：python3 mock_upstream.py 8000 sk-test-123
"""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REQUIRE_KEY = sys.argv[2] if len(sys.argv) > 2 else ""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._json(200, {"object": "list", "data": [
                {"id": "company-gpt-pro", "object": "model", "owned_by": "corp"},
                {"id": "company-embed-v2", "object": "model", "owned_by": "corp"},
            ]})
        return self._json(404, {"error": "nope"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {}

        # 校验 relay 是否把真实 key 塞进来了
        auth = self.headers.get("Authorization", "")
        if REQUIRE_KEY and auth != "Bearer " + REQUIRE_KEY:
            return self._json(401, {"error": {"message": "upstream: bad key"}})

        model = payload.get("model") or "company-gpt-pro"
        text = "收到啦，这台上游在 %s 正常工作。" % time.strftime("%H:%M:%S")

        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for i, piece in enumerate(text):
                ev = {"id": "chatcmpl-mock", "object": "chat.completion.chunk",
                      "model": model,
                      "choices": [{"index": 0, "delta": {"content": piece},
                                   "finish_reason": None}]}
                data = ("data: " + json.dumps(ev, ensure_ascii=False) + "\n\n").encode()
                self.wfile.write(("%x\r\n" % len(data)).encode() + data + b"\r\n")
                self.wfile.flush()
                time.sleep(0.12)                     # 故意慢，方便看是不是逐字到达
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
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    print("mock upstream on 127.0.0.1:%d" % port, flush=True)
    srv.serve_forever()
