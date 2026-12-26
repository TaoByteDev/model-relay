#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试脚手架：拉进程、找空闲端口、发请求。零第三方依赖。"""

import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable or "python3"

TOK_TAO = "TAAA1111222233334444555566667777"      # 限流 + 白名单
TOK_UNCLE = "UBBB1111222233334444555566667777"    # 全部模型
TOK_FLOW = "TCCC1111222233334444555566667777"     # 只用来测流式
TOK_SOLO = "TDDD1111222233334444555566667777"     # 白名单里只有 company-gpt-pro
TOK_TEMP = "TEEE1111222233334444555566667777"     # 专门拿来吊销
TOK_TLST = "TFFF1111222233334444555566667777"     # 专门拿来测 TLS


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def write_tokens(path, drop=()):
    rows = [
        ("tao", TOK_TAO, "company-gpt-pro", "2"),
        ("uncle", TOK_UNCLE, "-", "0"),
        ("flow", TOK_FLOW, "-", "0"),
        ("solo", TOK_SOLO, "company-gpt-pro", "0"),
        ("temp", TOK_TEMP, "-", "0"),
        ("tlst", TOK_TLST, "-", "0"),
    ]
    with open(path, "w", encoding="utf-8") as f:
        for name, tok, models, rpm in rows:
            if name in drop:
                continue
            f.write("%s %s %s %s\n" % (name, tok, models, rpm))


def wait_port(port, timeout=15.0, tls=False):
    end = time.time() + timeout
    while time.time() < end:
        try:
            s = socket.create_connection(("127.0.0.1", port), timeout=0.5)
            if tls:
                ctx = ssl._create_unverified_context()
                s = ctx.wrap_socket(s, server_hostname="localhost")
            s.close()
            return True
        except OSError:
            time.sleep(0.1)
    return False


def start(cmd, env=None, log_path=None):
    e = dict(os.environ)
    e.update(env or {})
    out = open(log_path, "ab") if log_path else subprocess.DEVNULL
    p = subprocess.Popen(cmd, cwd=ROOT, env=e,
                         stdout=out, stderr=subprocess.STDOUT)
    p._log_path = log_path
    return p


def stop(p):
    if p is None:
        return
    try:
        p.terminate()
        p.wait(timeout=5)
    except Exception:
        try:
            p.kill()
        except Exception:
            pass


def request(port, method, path, body=None, token=None, headers=None,
            timeout=30, tls=False, raw_headers=None):
    """返回 (status, headers dict, body bytes)。"""
    if tls:
        ctx = ssl._create_unverified_context()
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=timeout, context=ctx)
    else:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    if body is not None and not isinstance(body, (bytes, bytearray)):
        body = json.dumps(body, ensure_ascii=False).encode()
        h.setdefault("Content-Type", "application/json")
    try:
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        data = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data
    finally:
        try:
            conn.close()
        except Exception:
            pass


def jbody(data):
    return json.loads(data.decode("utf-8", "ignore"))


def raw_http(port, request_text, timeout=10.0):
    """发原始请求文本，把响应收完（含 body）。用来测 chunked / 坏 Content-Length。"""
    s = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    s.sendall(request_text.encode())
    chunks = []
    try:
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    except socket.timeout:
        pass
    finally:
        s.close()
    return b"".join(chunks).decode("utf-8", "ignore")


def read_log(path):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                out.append({"raw": line})
    return out
