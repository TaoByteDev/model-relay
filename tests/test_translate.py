#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""translate.py 的行为测试：共用令牌、默认本地翻译、双向翻译、流式、体积上限、吊销。"""

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

import support as S


class TransBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="trans-test-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.mock_log = os.path.join(cls.tmp, "mock.jsonl")
        cls.up_port = S.free_port()
        cls.up = S.start([S.PY, "tests/mock_upstream.py"],
                         env={"MOCK_PORT": str(cls.up_port), "MOCK_KEY": "sk-test-123",
                              "MOCK_LOG": cls.mock_log},
                         log_path=os.path.join(cls.tmp, "up.log"))
        assert S.wait_port(cls.up_port)

        cls.port = S.free_port()          # 8080
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "TOKENS_RELOAD_SEC": "0.3",
            "UPSTREAM_BASE": "http://127.0.0.1:%d/v1" % cls.up_port,
            "UPSTREAM_KEY": "sk-test-123",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "relay.log"))
        assert S.wait_port(cls.port)

        cls.tport = S.free_port()         # 8081
        cls.trans_log = os.path.join(cls.tmp, "trans.log")
        cls.trans = S.start([S.PY, "translate.py"], env={
            "TOKENS_FILE": cls.tokens,
            "TOKENS_RELOAD_SEC": "0.3",
            "RELAY_URL": "http://127.0.0.1:%d" % cls.port,
            "TRANS_LISTEN": "127.0.0.1",
            "TRANS_PORT": str(cls.tport),
            "TRANS_BACKEND": "upstream",
            "TRANS_MODE": "auto",
            "TRANS_MAX_BODY_MB": "1",
            "ACCESS_LOG": "off",
        }, log_path=cls.trans_log)
        assert S.wait_port(cls.tport)

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.trans)
        S.stop(cls.relay)
        S.stop(cls.up)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------- 隐私 ----------
    def test_01_healthz_is_minimal(self):
        st, _, data = S.request(self.tport, "GET", "/healthz")
        self.assertEqual(st, 200)
        obj = S.jbody(data)
        self.assertRegex(obj["version"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(sorted(obj), ["auth", "ok", "role", "version"])
        self.assertEqual(obj["role"], "translate")
        self.assertEqual(obj["auth"], "required")

    def test_02_default_backend_is_upstream(self):
        """不配 TRANS_BACKEND 时，绝不能自己往外发请求。"""
        env = {k: v for k, v in os.environ.items() if not k.startswith("TRANS_")}
        p = subprocess.run([S.PY, "-c", "import translate as t;print(t.BACKEND)"],
                           cwd=S.ROOT, env=env, capture_output=True, timeout=30)
        self.assertEqual(p.stdout.decode().strip(), "upstream")
        env["TRANS_BACKEND"] = "auto"
        p2 = subprocess.run([S.PY, "-c", "import translate as t;print(t.BACKEND)"],
                            cwd=S.ROOT, env=env, capture_output=True, timeout=30)
        self.assertEqual(p2.stdout.decode().strip(), "upstream")

    # ---------- 一、认证一致 ----------
    def test_03_no_token_401(self):
        st, _, _ = S.request(self.tport, "GET", "/v1/models")
        self.assertEqual(st, 401)

    def test_04_same_token_both_ports(self):
        st_8080, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_UNCLE)
        st_8081, _, _ = S.request(self.tport, "GET", "/v1/models", token=S.TOK_UNCLE)
        self.assertEqual((st_8080, st_8081), (200, 200))

    def test_05_quota_shared_between_ports(self):
        """同一个令牌在两个端口共用一分钟额度（tao = 2 次/分钟）。"""
        a, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_TAO)
        b, _, _ = S.request(self.tport, "GET", "/v1/models", token=S.TOK_TAO)
        c, _, _ = S.request(self.tport, "GET", "/v1/models", token=S.TOK_TAO)
        self.assertEqual((a, b), (200, 200))
        self.assertEqual(c, 429)

    # ---------- 四、翻译 ----------
    def test_06_non_stream_chinese_in_chinese_out(self):
        before = len(S.read_log(self.mock_log))
        st, _, data = S.request(
            self.tport, "POST", "/v1/chat/completions", token=S.TOK_UNCLE,
            body={"model": "company-gpt-pro",
                  "messages": [{"role": "user", "content": "你好，介绍一下自己"}]})
        self.assertEqual(st, 200)
        out = S.jbody(data)
        self.assertEqual(out["choices"][0]["message"]["content"], "这是回答。")
        # 上游确实收到的是英文（说明"中文进 -> 翻英文"发生了）
        bodies = [e.get("body", "") for e in S.read_log(self.mock_log)[before:]]
        self.assertTrue(any("Hello world." in b for b in bodies),
                        "上游没收到英文译文：%r" % bodies)

    def test_07_stream_chinese_in_chinese_out(self):
        st, hdrs, data = S.request(
            self.tport, "POST", "/v1/chat/completions", token=S.TOK_UNCLE,
            body={"model": "company-gpt-pro", "stream": True,
                  "messages": [{"role": "user", "content": "你好，介绍一下自己"}]})
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("content-type", ""))
        text = data.decode("utf-8", "ignore")
        self.assertIn("这是回答", text)
        self.assertIn("[DONE]", text)
        # 上游的结束块要能穿过翻译层
        self.assertIn('"finish_reason": "stop"', text)
        self.assertIn('"usage"', text)

    def test_08_query_string_kept(self):
        before = len(S.read_log(self.mock_log))
        st, _, _ = S.request(self.tport, "GET", "/v1/models?api-version=2024-08-01",
                             token=S.TOK_UNCLE)
        self.assertEqual(st, 200)
        paths = [e.get("path", "") for e in S.read_log(self.mock_log)[before:]]
        self.assertTrue(any("api-version=2024-08-01" in p for p in paths), paths)

    def test_09_body_limit(self):
        # 只发头不发体：翻译层应该在读体之前就把 413 打回来（fail fast）
        data = S.raw_http(self.tport,
                          "POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
                          "Authorization: Bearer %s\r\n"
                          "Content-Type: application/json\r\n"
                          "Content-Length: %d\r\n\r\n" % (S.TOK_UNCLE, 2 * 1024 * 1024))
        self.assertIn("413", data.split("\r\n")[0])
        self.assertIn("too_large", data)

    def test_10_chunked_rejected(self):
        data = S.raw_http(self.tport,
                          "POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\n"
                          "Authorization: Bearer %s\r\nTransfer-Encoding: chunked\r\n\r\n"
                          "10\r\n{}\r\n0\r\n\r\n" % S.TOK_UNCLE)
        self.assertIn("411", data.split("\r\n")[0])

    def test_11_revocation_on_8081(self):
        st_before, _, _ = S.request(self.tport, "GET", "/v1/models", token=S.TOK_TEMP)
        self.assertEqual(st_before, 200)
        S.write_tokens(self.tokens, drop=("temp",))
        time.sleep(1.0)
        st_after, _, _ = S.request(self.tport, "GET", "/v1/models", token=S.TOK_TEMP)
        self.assertEqual(st_after, 401)
        st_8080, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_TEMP)
        self.assertEqual(st_8080, 401, "8081 吊销了，8080 也必须同时失效")

    def test_12_logs_clean(self):
        with open(self.trans_log, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        self.assertNotIn("sk-test-123", text)
        for tok in (S.TOK_TAO, S.TOK_UNCLE, S.TOK_TEMP):
            self.assertNotIn(tok, text)
        self.assertNotIn("你好，介绍一下自己", text, "用户原文进了翻译层日志")
        self.assertNotIn("Hello world.", text)


@unittest.skipUnless(shutil.which("openssl"), "没有 openssl，跳过 HTTPS 链路测试")
class TransOverTlsTest(unittest.TestCase):
    """relay 开 HTTPS 时，翻译层要能带着证书验着连上去（自签也算）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="trans-tls-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.mock_log = os.path.join(cls.tmp, "mock.jsonl")
        cls.up_port = S.free_port()
        cls.up = S.start([S.PY, "tests/mock_upstream.py"],
                         env={"MOCK_PORT": str(cls.up_port), "MOCK_LOG": cls.mock_log},
                         log_path=os.path.join(cls.tmp, "up.log"))
        assert S.wait_port(cls.up_port)

        cls.cert = os.path.join(cls.tmp, "cert.pem")
        cls.key = os.path.join(cls.tmp, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", cls.key, "-out", cls.cert, "-days", "1",
                        "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                       check=True, capture_output=True)

        cls.port = S.free_port()
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "UPSTREAM_BASE": "http://127.0.0.1:%d/v1" % cls.up_port,
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "TLS_CERT": cls.cert,
            "TLS_KEY": cls.key,
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "relay.log"))
        assert S.wait_port(cls.port, tls=True)

        cls.tport = S.free_port()
        cls.trans = S.start([S.PY, "translate.py"], env={
            "TOKENS_FILE": cls.tokens,
            "RELAY_URL": "https://127.0.0.1:%d" % cls.port,
            "RELAY_CA": cls.cert,
            "TRANS_LISTEN": "127.0.0.1",
            "TRANS_PORT": str(cls.tport),
            "TRANS_BACKEND": "upstream",
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "trans.log"))
        assert S.wait_port(cls.tport)

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.trans)
        S.stop(cls.relay)
        S.stop(cls.up)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_translate_through_https_relay(self):
        st, _, data = S.request(
            self.tport, "POST", "/v1/chat/completions", token=S.TOK_UNCLE,
            body={"model": "company-gpt-pro",
                  "messages": [{"role": "user", "content": "你好"}]})
        self.assertEqual(st, 200)
        self.assertEqual(S.jbody(data)["choices"][0]["message"]["content"], "这是回答。")


class TransStartupTest(unittest.TestCase):
    def test_no_tokens_refuses(self):
        tmp = tempfile.mkdtemp()
        try:
            empty = os.path.join(tmp, "tokens")
            open(empty, "w").close()
            p = subprocess.run([S.PY, "translate.py"], cwd=S.ROOT,
                               env={**os.environ, "TOKENS_FILE": empty,
                                    "CLIENT_TOKEN": "", "CLIENT_TOKENS": "",
                                    "TRANS_PORT": str(S.free_port()),
                                    "TRANS_LISTEN": "127.0.0.1"},
                               capture_output=True, timeout=20)
            self.assertEqual(p.returncode, 2)
            self.assertRegex((p.stdout + p.stderr).decode("utf-8", "ignore"),
                            "拒绝启动|refus\\w* to start")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
