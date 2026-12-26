#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RPM 限流语义：按"外部请求"计数，翻译层的内部转发不再扣一次。

定义（README 里也是这么写的）：
  RPM = 每个令牌每分钟能发起的**外部** API 请求数。
  8080 和 8081 共用同一份计数（同一个令牌，在哪个口用都算在一起）。
  翻译层为了翻译而回头调 8080 的那几次是内部调用，不占用户额度。
"""

import json
import os
import shutil
import tempfile
import unittest

import support as S


TOK_Q1 = "TQ111111222233334444555566667777"   # 只测 8080 内部豁免
TOK_Q2 = "TQ222222222233334444555566667777"   # 只测 8081 不多扣
TOK_Q3 = "TQ333333222233334444555566667777"   # 只测 两个口共同计数


def write_quota_tokens(path):
    rows = [
        ("q1", TOK_Q1, "-", "2"),
        ("q2", TOK_Q2, "-", "2"),
        ("q3", TOK_Q3, "-", "2"),
    ]
    with open(path, "w", encoding="utf-8") as f:
        for name, tok, models, rpm in rows:
            f.write("%s %s %s %s\n" % (name, tok, models, rpm))


class Quota(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="quota-test-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        write_quota_tokens(cls.tokens)
        cls.keyfile = os.path.join(cls.tmp, "run", "internal.key")

        cls.mock_log = os.path.join(cls.tmp, "mock.jsonl")
        cls.up_port = S.free_port()
        cls.up = S.start([S.PY, "tests/mock_upstream.py"],
                         env={"MOCK_PORT": str(cls.up_port), "MOCK_KEY": "sk-test-123",
                              "MOCK_LOG": cls.mock_log},
                         log_path=os.path.join(cls.tmp, "up.log"))
        assert S.wait_port(cls.up_port)

        cls.port = S.free_port()
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "TOKENS_RELOAD_SEC": "0.3",
            "UPSTREAM_BASE": "http://127.0.0.1:%d/v1" % cls.up_port,
            "UPSTREAM_KEY": "sk-test-123",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "INTERNAL_KEY_FILE": cls.keyfile,
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "relay.log"))
        assert S.wait_port(cls.port)

        cls.tport = S.free_port()
        cls.trans = S.start([S.PY, "translate.py"], env={
            "TOKENS_FILE": cls.tokens,
            "TOKENS_RELOAD_SEC": "0.3",
            "RELAY_URL": "http://127.0.0.1:%d" % cls.port,
            "TRANS_LISTEN": "127.0.0.1",
            "TRANS_PORT": str(cls.tport),
            "TRANS_BACKEND": "upstream",
            "TRANS_MODE": "auto",
            "INTERNAL_KEY_FILE": cls.keyfile,
            "ACCESS_LOG": "off",
        }, log_path=os.path.join(cls.tmp, "trans.log"))
        assert S.wait_port(cls.tport)

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.trans)
        S.stop(cls.relay)
        S.stop(cls.up)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------- 工具 ----------
    def key(self):
        with open(self.keyfile, "r", encoding="utf-8") as f:
            return f.read().strip()

    def chat(self, port, tok, text="hi", extra_headers=None, stream=False):
        body = {"model": "company-gpt-pro",
                "messages": [{"role": "user", "content": text}]}
        if stream:
            body["stream"] = True
        return S.request(port, "POST", "/v1/chat/completions", body=body,
                         token=tok, headers=extra_headers or {}, timeout=40)

    # ---------- 内部凭据本身 ----------
    def test_01_internal_key_created_0600(self):
        path = self.keyfile
        self.assertTrue(os.path.exists(path), "启动后应该自动生成内部凭据文件")
        st = os.stat(path)
        self.assertEqual(st.st_mode & 0o777, 0o600)
        self.assertGreaterEqual(len(self.key()), 32)

    def test_02_fake_internal_header_does_not_skip_quota(self):
        """随便填个 X-Relay-Internal 不能白嫖额度。"""
        for _ in range(2):
            st, _, _ = self.chat(self.port, TOK_Q1,
                                 extra_headers={"X-Relay-Internal": "deadbeef"})
            self.assertEqual(st, 200)
        st, _, _ = self.chat(self.port, TOK_Q1,
                             extra_headers={"X-Relay-Internal": "deadbeef"})
        self.assertEqual(st, 429, "错标记照样算额度，第 3 次该被限")

    # ---------- 8080：真内部调用不扣额度 ----------
    def test_03_internal_calls_free_on_8080(self):
        key = self.key()
        for i in range(5):
            st, _, data = self.chat(self.port, TOK_Q1,
                                    extra_headers={"X-Relay-Internal": key})
            self.assertEqual(st, 200, "第 %d 次内部调用不该被限流：%r" % (i + 1, data[:120]))

    # ---------- 8081：翻译层的内部调用不额外扣 ----------
    def test_04_translate_does_not_double_charge(self):
        """令牌 rpm=2：走 8081 问中文，翻译来回要调 8080 好几次。
        如果内部调用也计数，第一次就该 429。"""
        for i in range(2):
            st, _, data = self.chat(self.tport, TOK_Q2, text="你好，介绍一下你自己")
            self.assertEqual(st, 200, "第 %d 次外部请求被提前限流了：%r" % (i + 1, data[:160]))
        st, _, data = self.chat(self.tport, TOK_Q2, text="再来一句")
        self.assertEqual(st, 429, "第 3 次外部请求应该被限流")
        self.assertEqual(S.jbody(data)["error"]["type"], "rate_limited")

    # ---------- 两个端口同一份计数 ----------
    def test_05_same_counter_across_ports(self):
        st, _, _ = self.chat(self.tport, TOK_Q3, text="第一问")
        self.assertEqual(st, 200)
        st, _, _ = self.chat(self.port, TOK_Q3, text="第二问")
        self.assertEqual(st, 200)
        st, _, _ = self.chat(self.tport, TOK_Q3, text="第三问")
        self.assertEqual(st, 429, "8080 用掉的额度要算进 8081")

    # ---------- 流式也走同一条路 ----------
    def test_06_stream_path_also_free_internally(self):
        # TOK_Q1 的额度已在 test_02 用完，这里只验"内部调用不受影响"
        key = self.key()
        st, _, _ = self.chat(self.port, TOK_Q1,
                             extra_headers={"X-Relay-Internal": key}, stream=True)
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
