#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""翻译层消息角色处理：只翻 role=user，别的角色一律原样。

这里不拉服务，直接调 translate.rewrite_messages，把真正发往模型的那一步
换成假的（记录"翻了哪几段"），所以能精确断言"谁被改了、谁没被改"。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("TRANS_MODE", "auto")
import translate as T  # noqa: E402


def has_cjk(s):
    return any("\u4e00" <= ch <= "\u9fff" for ch in (s or ""))


class Roles(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self._orig = T.trans_text_in

        def fake(text, model, token=""):
            self.calls.append(text)
            if has_cjk(text):
                return ("EN(" + text + ")", True)
            return (text, False)

        T.trans_text_in = fake
        self._orig_mode = T.MODE
        T.MODE = "auto"

    def tearDown(self):
        T.trans_text_in = self._orig
        T.MODE = self._orig_mode

    def run_msgs(self, msgs):
        payload, spoke_zh = T.rewrite_messages({"messages": msgs}, "m", "tok")
        return payload["messages"], spoke_zh

    # ---------------- 不该动的角色 ----------------
    def test_system_message_not_translated(self):
        msgs, _ = self.run_msgs([
            {"role": "system", "content": "你是公司内部的助手，只回答技术问题。"},
            {"role": "user", "content": "你好"},
        ])
        self.assertEqual(msgs[0]["content"], "你是公司内部的助手，只回答技术问题。")
        self.assertEqual(msgs[1]["content"], "EN(你好)")

    def test_developer_message_not_translated(self):
        msgs, _ = self.run_msgs([
            {"role": "developer", "content": "请用中文回答，不要输出代码。"},
            {"role": "user", "content": "hello"},
        ])
        self.assertEqual(msgs[0]["content"], "请用中文回答，不要输出代码。")
        self.assertEqual(msgs[1]["content"], "hello")

    def test_assistant_history_not_translated(self):
        msgs, _ = self.run_msgs([
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "你好，我是助手。"},
            {"role": "user", "content": "hi again"},
        ])
        self.assertEqual(msgs[1]["content"], "你好，我是助手。")
        self.assertEqual(msgs[2]["content"], "hi again")

    def test_tool_message_not_translated(self):
        tool = {"role": "tool", "tool_call_id": "call_1",
                "content": "查询结果：今天北京晴，25 度。"}
        msgs, _ = self.run_msgs([
            {"role": "user", "content": "查一下天气"},
            tool,
        ])
        self.assertEqual(msgs[1]["content"], "查询结果：今天北京晴，25 度。")
        self.assertEqual(msgs[1]["tool_call_id"], "call_1")

    # ---------------- 该动的：只动 user ----------------
    def test_current_user_still_translated(self):
        msgs, spoke = self.run_msgs([{"role": "user", "content": "介绍一下你自己"}])
        self.assertEqual(msgs[0]["content"], "EN(介绍一下你自己)")
        self.assertTrue(spoke)

    def test_english_user_not_flagged_by_chinese_history(self):
        """历史里全是中文，这一轮用户说英文 —— 不能当成"说中文"去翻回来。"""
        msgs, spoke = self.run_msgs([
            {"role": "system", "content": "你是一个助手。"},
            {"role": "user", "content": "第一个问题，用中文问。"},
            {"role": "assistant", "content": "这是中文回答。"},
            {"role": "user", "content": "now answer in English please"},
        ])
        self.assertFalse(spoke, "spoke_zh 只看本轮，不该被历史带偏")
        self.assertEqual(msgs[3]["content"], "now answer in English please")

    def test_multiturn_only_user_changed(self):
        msgs, _ = self.run_msgs([
            {"role": "system", "content": "系统提示：中文。"},
            {"role": "user", "content": "第一问"},
            {"role": "assistant", "content": "第一答：中文。"},
            {"role": "user", "content": "第二问"},
        ])
        self.assertEqual([m["content"] for m in msgs], [
            "系统提示：中文。",
            "EN(第一问)",
            "第一答：中文。",
            "EN(第二问)",
        ])

    def test_non_text_parts_untouched(self):
        user = {"role": "user", "content": [
            {"type": "text", "text": "这张图里是什么"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
        ]}
        msgs, spoke = self.run_msgs([user])
        self.assertEqual(msgs[0]["content"][0]["text"], "EN(这张图里是什么)")
        self.assertEqual(msgs[0]["content"][1],
                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}})
        self.assertTrue(spoke)

    def test_tool_calls_in_assistant_preserved(self):
        asst = {"role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "type": "function",
                                "function": {"name": "get_weather",
                                             "arguments": "{\"city\":\"北京\"}"}}]}
        msgs, _ = self.run_msgs([{"role": "user", "content": "hello"}, asst])
        self.assertEqual(msgs[1]["tool_calls"], asst["tool_calls"])
        self.assertIsNone(msgs[1]["content"])

    # ---------------- MODE=always ----------------
    def test_always_mode_still_only_user(self):
        T.MODE = "always"
        msgs, spoke = self.run_msgs([
            {"role": "system", "content": "系统"},
            {"role": "user", "content": "english question"},
        ])
        self.assertTrue(spoke, "always 模式下回包要翻回中文")
        self.assertEqual(msgs[0]["content"], "系统")
        self.assertEqual(msgs[1]["content"], "english question")


if __name__ == "__main__":
    unittest.main(verbosity=2)
