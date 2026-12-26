#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay.py 的行为测试：认证、隔离、吊销、限流、查询串、传输方式、流式、日志卫生、TLS。"""

import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

import support as S

REL_TIMEOUT = 20


class RelayBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="relay-test-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.mock_log = os.path.join(cls.tmp, "mock.jsonl")
        cls.up_port = S.free_port()
        cls.up = S.start([S.PY, "tests/mock_upstream.py"],
                         env={"MOCK_PORT": str(cls.up_port), "MOCK_KEY": "sk-test-123",
                              "MOCK_LOG": cls.mock_log},
                         log_path=os.path.join(cls.tmp, "up.log"))
        assert S.wait_port(cls.up_port), "假上游没起来"

        cls.port = S.free_port()
        cls.relay_log = os.path.join(cls.tmp, "relay.log")
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "TOKENS_RELOAD_SEC": "0.3",
            "UPSTREAM_BASE": "http://127.0.0.1:%d/v1" % cls.up_port,
            "UPSTREAM_KEY": "sk-test-123",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "ACCESS_LOG": "on",
            "LOG_LEVEL": "info",
        }, log_path=cls.relay_log)
        assert S.wait_port(cls.port), "网关没起来"

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.relay)
        S.stop(cls.up)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------- 一、认证 ----------
    def test_01_healthz_hides_upstream(self):
        st, _, data = S.request(self.port, "GET", "/healthz")
        self.assertEqual(st, 200)
        obj = S.jbody(data)
        self.assertNotIn("upstream", obj)
        self.assertNotIn("ts", obj)
        self.assertEqual(obj["role"], "relay")
        self.assertEqual(obj["auth"], "required")

    def test_02_no_token_is_401(self):
        st, _, _ = S.request(self.port, "GET", "/v1/models")
        self.assertEqual(st, 401)

    def test_03_wrong_token_is_401(self):
        st, _, _ = S.request(self.port, "GET", "/v1/models", token="nope-nope")
        self.assertEqual(st, 401)

    def test_04_valid_token_passes(self):
        st, _, data = S.request(self.port, "GET", "/v1/models", token=S.TOK_UNCLE)
        self.assertEqual(st, 200)
        self.assertEqual(S.jbody(data)["data"][0]["id"], "company-gpt-pro")

    def test_05_whoami_only_self(self):
        st, _, a = S.request(self.port, "GET", "/whoami", token=S.TOK_UNCLE)
        st2, _, b = S.request(self.port, "GET", "/whoami", token=S.TOK_SOLO)
        self.assertEqual((st, st2), (200, 200))
        a, b = S.jbody(a), S.jbody(b)
        self.assertEqual(a["name"], "uncle")
        self.assertEqual(b["name"], "solo")
        self.assertNotEqual(a["token_fp"], b["token_fp"])
        # 只回答自己那一份：不出现别的令牌名字/指纹
        self.assertNotIn("tao", json.dumps(a, ensure_ascii=False))
        self.assertNotIn("uncle", json.dumps(b, ensure_ascii=False))

    def test_06_model_whitelist_per_token(self):
        body = {"model": "company-embed-v2", "messages": [{"role": "user", "content": "hi"}]}
        st_solo, _, _ = S.request(self.port, "POST", "/v1/chat/completions",
                                 body=body, token=S.TOK_SOLO)
        st_uncle, _, _ = S.request(self.port, "POST", "/v1/chat/completions",
                                  body=body, token=S.TOK_UNCLE)
        self.assertEqual(st_solo, 403)
        self.assertEqual(st_uncle, 200)

    def test_07_rate_limit_per_token(self):
        body = {"model": "company-gpt-pro", "messages": [{"role": "user", "content": "hi"}]}
        codes = [S.request(self.port, "POST", "/v1/chat/completions",
                           body=body, token=S.TOK_TAO)[0] for _ in range(3)]
        self.assertEqual(codes[:2], [200, 200])
        self.assertEqual(codes[2], 429)
        # 别人不受影响
        st_other, _, _ = S.request(self.port, "POST", "/v1/chat/completions",
                                  body=body, token=S.TOK_UNCLE)
        self.assertEqual(st_other, 200)

    # ---------- 四、转发正确性 ----------
    def test_08_query_string_forwarded(self):
        before = len(S.read_log(self.mock_log))
        st, _, _ = S.request(self.port, "GET", "/v1/models?api-version=2024-08-01&x=1",
                             token=S.TOK_UNCLE)
        self.assertEqual(st, 200)
        entries = S.read_log(self.mock_log)[before:]
        self.assertTrue(entries, "假上游没收到请求")
        self.assertIn("api-version=2024-08-01", entries[-1]["path"])
        self.assertIn("&x=1", entries[-1]["path"])

    def test_09_chunked_body_rejected(self):
        req = ("POST /v1/chat/completions HTTP/1.1\r\n"
               "Host: 127.0.0.1\r\n"
               "Authorization: Bearer %s\r\n"
               "Transfer-Encoding: chunked\r\n"
               "Content-Type: application/json\r\n\r\n"
               "10\r\n{\"model\":\"x\"}\r\n0\r\n\r\n" % S.TOK_UNCLE)
        data = S.raw_http(self.port, req)
        self.assertIn("411", data.split("\r\n")[0])
        self.assertIn("length_required", data)

    def test_10_bad_content_length_rejected(self):
        req = ("POST /v1/chat/completions HTTP/1.1\r\n"
               "Host: 127.0.0.1\r\n"
               "Authorization: Bearer %s\r\n"
               "Content-Length: abc\r\n\r\n" % S.TOK_UNCLE)
        data = S.raw_http(self.port, req)
        self.assertIn("400", data.split("\r\n")[0])

    def test_11_stream_is_incremental(self):
        body = {"model": "company-gpt-pro", "stream": True,
                "messages": [{"role": "user", "content": "hi"}]}
        st, hdrs, data = S.request(self.port, "POST", "/v1/chat/completions",
                                  body=body, token=S.TOK_FLOW)
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("content-type", ""))
        text = data.decode("utf-8", "ignore")
        # 逐块到达：客户端读到的中间块数 > 1（一次性吞掉的话只有一两个大块）
        self.assertGreaterEqual(text.count("data: "), 5)
        self.assertIn("[DONE]", text)
        # 上游的 finish_reason 和 usage 没丢
        self.assertIn('"finish_reason": "stop"', text)
        self.assertIn('"usage"', text)
        # 上游的响应头元数据还在
        self.assertEqual(hdrs.get("x-request-id"), "req-mock-1")
        self.assertIn("x-relay-version", hdrs)

    def test_12_cors_off_by_default(self):
        st, hdrs, _ = S.request(self.port, "OPTIONS", "/v1/models")
        self.assertEqual(st, 204)
        self.assertNotIn("access-control-allow-origin", hdrs)

    # ---------- 二、隐私：日志卫生 ----------
    def test_13_logs_have_no_secret(self):
        with open(self.relay_log, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        self.assertNotIn("sk-test-123", text, "上游 key 进了日志")
        for tok in (S.TOK_TAO, S.TOK_UNCLE, S.TOK_FLOW, S.TOK_SOLO):
            self.assertNotIn(tok, text, "完整令牌进了日志")
        # 也不该出现用户说的话
        self.assertNotIn("This is a reply", text)
        self.assertNotIn('"messages"', text)

    # ---------- 一、吊销 ----------
    def test_14_revocation_takes_effect(self):
        st_before, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_TEMP)
        self.assertEqual(st_before, 200)
        S.write_tokens(self.tokens, drop=("temp",))
        time.sleep(1.0)                      # 热加载窗口（测试里配的 0.3 秒）
        st_after, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_TEMP)
        self.assertEqual(st_after, 401)
        # 别人还在，没被误杀
        st_other, _, _ = S.request(self.port, "GET", "/v1/models", token=S.TOK_UNCLE)
        self.assertEqual(st_other, 200)


class RelayStartupTest(unittest.TestCase):
    """启动期必须拒绝：没令牌 / 令牌文件读不出来。"""

    def _run(self, env):
        p = subprocess.run([S.PY, "relay.py"], cwd=S.ROOT, env={**os.environ, **env},
                           capture_output=True, timeout=REL_TIMEOUT)
        return p.returncode, (p.stdout + p.stderr).decode("utf-8", "ignore")

    def test_no_tokens_refuses(self):
        tmp = tempfile.mkdtemp()
        try:
            empty = os.path.join(tmp, "tokens")
            open(empty, "w").close()
            rc, out = self._run({"TOKENS_FILE": empty, "CLIENT_TOKEN": "",
                                 "CLIENT_TOKENS": "", "LISTEN_PORT": str(S.free_port()),
                                 "LISTEN_HOST": "127.0.0.1"})
            self.assertEqual(rc, 2, out)
            self.assertRegex(out, "拒绝启动|refus\\w* to start")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_missing_tokens_file_refuses(self):
        rc, out = self._run({"TOKENS_FILE": "/nonexistent/model-relay/tokens",
                             "CLIENT_TOKEN": "", "CLIENT_TOKENS": "",
                             "LISTEN_PORT": str(S.free_port()),
                             "LISTEN_HOST": "127.0.0.1"})
        self.assertEqual(rc, 2, out)
        self.assertRegex(out, "拒绝启动|refus\\w* to start")

    def test_bad_token_line_refuses(self):
        tmp = tempfile.mkdtemp()
        try:
            bad = os.path.join(tmp, "tokens")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("onlyname\n")          # 少一列，等于这条令牌没有令牌
            rc, out = self._run({"TOKENS_FILE": bad, "CLIENT_TOKEN": "", "CLIENT_TOKENS": "",
                                 "LISTEN_PORT": str(S.free_port()),
                                 "LISTEN_HOST": "127.0.0.1"})
            self.assertEqual(rc, 2, out)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(shutil.which("openssl"), "没有 openssl，跳过 HTTPS 测试")
class RelayTlsTest(unittest.TestCase):
    """可选 HTTPS：证书给上就必须走 TLS，明文连不上。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="relay-tls-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.cert = os.path.join(cls.tmp, "cert.pem")
        cls.key = os.path.join(cls.tmp, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", cls.key, "-out", cls.cert, "-days", "1",
                        "-subj", "/CN=localhost"], check=True, capture_output=True)
        cls.port = S.free_port()
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "UPSTREAM_BASE": "http://127.0.0.1:9/v1",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "TLS_CERT": cls.cert,
            "TLS_KEY": cls.key,
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "relay.log"))
        assert S.wait_port(cls.port, tls=True), "TLS 网关没起来"

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.relay)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_healthz_over_https(self):
        st, _, data = S.request(self.port, "GET", "/healthz", tls=True)
        self.assertEqual(st, 200)
        self.assertRegex(S.jbody(data)["version"], r"^\d+\.\d+\.\d+$")

    def test_https_requires_token(self):
        st, _, _ = S.request(self.port, "GET", "/v1/models", tls=True)
        self.assertEqual(st, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
