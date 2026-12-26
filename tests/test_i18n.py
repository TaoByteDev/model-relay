#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""界面语言测试（MR_LANG）。

要保证两件事：
  1. 用户能看到的文案（HTTP 错误 message、日志）确实跟着 MR_LANG 变。
  2. 换个语言，API 一个字段都不变（结构、字段名、状态码完全一致）。
"""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

import support as S

CJK = re.compile(r"[\u4e00-\u9fff]")


class _LangBase:
    LANG = "en"
    EXPECT_CJK = False

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="i18n-%s-" % cls.LANG)
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.up_port = S.free_port()
        cls.up = S.start([S.PY, "tests/mock_upstream.py"],
                         env={"MOCK_PORT": str(cls.up_port), "MOCK_KEY": "sk-test-123",
                              "MOCK_LOG": os.path.join(cls.tmp, "mock.jsonl")},
                         log_path=os.path.join(cls.tmp, "up.log"))
        assert S.wait_port(cls.up_port), "假上游没起来"
        cls.port = S.free_port()
        cls.log = os.path.join(cls.tmp, "relay.log")
        cls.relay = S.start([S.PY, "relay.py"], env={
            "TOKENS_FILE": cls.tokens,
            "UPSTREAM_BASE": "http://127.0.0.1:%d/v1" % cls.up_port,
            "UPSTREAM_KEY": "sk-test-123",
            "LISTEN_HOST": "127.0.0.1",
            "LISTEN_PORT": str(cls.port),
            "ACCESS_LOG": "on",
            "LOG_LEVEL": "info",
            "MR_LANG": cls.LANG,
        }, log_path=cls.log)
        assert S.wait_port(cls.port), "网关没起来"
        # 故意用错令牌打一发：让 401 同时出现在响应和日志里
        S.request(cls.port, "GET", "/v1/models", token="WRONG-TOKEN-000")
        S.request(cls.port, "GET", "/v2/models")

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.relay)
        S.stop(cls.up)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # ---------- HTTP 响应文案 ----------
    def test_401_message_language(self):
        st, _, data = S.request(self.port, "GET", "/v1/models", token="WRONG-TOKEN-000")
        self.assertEqual(st, 401)
        msg = S.jbody(data)["error"]["message"]
        self.assertEqual(bool(CJK.search(msg)), self.EXPECT_CJK, msg)

    def test_404_message_language(self):
        st, _, data = S.request(self.port, "GET", "/v2/models", token=S.TOK_UNCLE)
        self.assertEqual(st, 404)
        msg = S.jbody(data)["error"]["message"]
        self.assertEqual(bool(CJK.search(msg)), self.EXPECT_CJK, msg)

    # ---------- 日志文案 ----------
    def test_log_language(self):
        import json
        joined = "\n".join(json.dumps(x, ensure_ascii=False)
                            for x in S.read_log(self.log))
        self.assertTrue(joined.strip(), "日志是空的")
        self.assertEqual(bool(CJK.search(joined)), self.EXPECT_CJK, joined[-400:])

    # ---------- 换语言不改 API ----------
    def test_healthz_structure_unchanged(self):
        st, _, data = S.request(self.port, "GET", "/healthz")
        self.assertEqual(st, 200)
        obj = S.jbody(data)
        self.assertEqual(sorted(obj), ["auth", "ok", "role", "version"])
        self.assertEqual(obj["role"], "relay")
        self.assertNotIn("upstream", obj)

    def test_success_path_not_translated(self):
        """正常请求的响应体是上游原样内容，不许被语言层动。"""
        body = {"model": "company-gpt-pro",
                "messages": [{"role": "user", "content": "hello"}]}
        st, _, data = S.request(self.port, "POST", "/v1/chat/completions",
                                body=body, token=S.TOK_UNCLE)
        self.assertEqual(st, 200)
        obj = S.jbody(data)
        self.assertEqual(obj["object"], "chat.completion")


class I18nEnglishTest(_LangBase, unittest.TestCase):
    LANG = "en"
    EXPECT_CJK = False


class I18nChineseTest(_LangBase, unittest.TestCase):
    LANG = "zh"
    EXPECT_CJK = True


class TranslateI18nTest(unittest.TestCase):
    """翻译层也要跟同一套 MR_LANG 走。"""

    LANG = "en"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="i18n-tr-")
        cls.tokens = os.path.join(cls.tmp, "tokens")
        S.write_tokens(cls.tokens)
        cls.port = S.free_port()
        cls.ikey = os.path.join(cls.tmp, "internal.key")
        cls.log = os.path.join(cls.tmp, "trans.log")
        cls.proc = S.start([S.PY, "translate.py"], env={
            "TOKENS_FILE": cls.tokens,
            "RELAY_URL": "http://127.0.0.1:1/v1",     # 故意连不上，不真的走链路
            "TRANS_LISTEN": "127.0.0.1",
            "TRANS_PORT": str(cls.port),
            "INTERNAL_KEY_FILE": cls.ikey,
            "MR_LANG": cls.LANG,
        }, log_path=cls.log)
        assert S.wait_port(cls.port), "翻译层没起来"

    @classmethod
    def tearDownClass(cls):
        S.stop(cls.proc)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_401_message_english(self):
        st, _, data = S.request(self.port, "GET", "/v1/models", token="WRONG-TOKEN-000")
        self.assertEqual(st, 401)
        msg = S.jbody(data)["error"]["message"]
        self.assertFalse(CJK.search(msg), msg)

    def test_unreachable_relay_message_english(self):
        st, _, data = S.request(self.port, "POST", "/v1/chat/completions",
                                body={"model": "company-gpt-pro",
                                      "messages": [{"role": "user", "content": "hi"}]},
                                token=S.TOK_UNCLE)
        self.assertGreaterEqual(st, 500)
        msg = S.jbody(data)["error"]["message"]
        self.assertFalse(CJK.search(msg), msg)


class TDictTest(unittest.TestCase):
    """T() 只翻认识的句子；不认识的必须原样返回，绝不许瞎猜。"""

    def _t(self, text, lang):
        code = ("import sys; sys.path.insert(0, %r); import relay; "
                "sys.stdout.write(relay.T(%r))" % (S.ROOT, text))
        env = dict(os.environ)
        env["MR_LANG"] = lang
        return subprocess.run([S.PY, "-c", code], cwd=S.ROOT, env=env,
                              capture_output=True, text=True).stdout

    def test_unknown_sentence_passthrough(self):
        s = "这句话不在字典里 123"
        self.assertEqual(self._t(s, "en"), s)

    def test_known_sentence_translated(self):
        self.assertEqual(self._t("token 不对", "en"), "invalid token")

    def test_non_string_passthrough(self):
        code = ("import sys; sys.path.insert(0, %r); import relay; "
                "print(relay.T(None), relay.T(42))" % S.ROOT)
        env = dict(os.environ)
        env["MR_LANG"] = "en"
        out = subprocess.run([S.PY, "-c", code], cwd=S.ROOT, env=env,
                             capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), "None 42")


if __name__ == "__main__":
    unittest.main()
