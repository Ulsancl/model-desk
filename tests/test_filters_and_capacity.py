"""Exercise the real parser and M5 preflight with no engine or network."""
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch

import assistant_tools
import capacity
from center import Desk
import model_hosts
from table_engine import query


class CompoundFilters(unittest.TestCase):
    rows = "회원구분,지점,금액\n일반인,울산,9000\n일반,울산,1000\n일반인,부산,5000"

    def test_natural_literal_and_quoted_conditions_agree(self):
        for prefix in ("회원구분이 일반인이고 지점이 울산인", "회원구분이 일반인이며, 지점이 울산인",
                       "회원구분=일반인, 지점=울산", '회원구분이 "일반인"이고 지점이 울산인',
                       '회원구분이 "일반인", 지점=울산'):
            with self.subTest(prefix=prefix):
                result = query(self.rows, prefix + " 금액 합계")
                self.assertEqual(result["value"], "9000")
                self.assertEqual(result["groups"][0]["lines"], [2])
        doc = {"title": "회원.csv", "body": self.rows}
        reply = assistant_tools.AutoTools(None, None).run(
            "docs", "회원구분이 일반인이고 지점이 울산인 금액 합계", "", [doc], {})
        self.assertIn("합계 9000", reply["references"][0]["excerpt"])

    def test_connector_does_not_fall_back_to_shorter_label(self):
        for suffix in ("인", "한", "만"):
            q = f"분류가 일반{suffix}이고 지점이 울산인 금액 합계"
            result = query("분류,지점,금액\n일반,울산,1000", q)
            self.assertEqual((result["status"], result["value"]), ("unsupported", ""))

    def test_ambiguous_separator_needs_explicit_value(self):
        for connector in (", ", " AND ", " 그리고 "):
            q = "회원구분이 일반인" + connector + "지점=울산 금액 합계"
            result = query(self.rows, q)
            self.assertEqual(result["status"], "unsupported")
            self.assertIn("따옴표", result["summary"])
            self.assertEqual(query("회원구분,지점,금액\n일반인,울산,9000", q)["value"], "9000")


class MistralCapacity(unittest.TestCase):
    def setUp(self):
        self.info = dict(service="nano-workbench-1", model="mistral-5-nano-local",
                         ready=True, context=1048576)
        self.used = 1048500
        self.hosts = model_hosts.Hosts()

    def request(self, model, route, *args, **kwargs):
        self.assertEqual(model, "mistral")
        if route == "/lab/status":
            return self.info.copy()
        self.assertEqual(route, "/v1/chat/completions/input_tokens")
        return dict(input_tokens=self.used)

    def test_old_center_context_reaches_status_and_count(self):
        with patch.object(model_hosts, "_request", side_effect=self.request), \
                patch.object(self.hosts, "_child", return_value=Mock(ready_once=True)):
            status = self.hosts.status("mistral", Path("."))
            self.assertEqual(status["context_tokens"], 1048576)
            for n in (76, 128):
                row = capacity.count("mistral", [], "high", status=status, host=self.hosts, max_tokens=n)
                self.assertEqual(row["remaining_tokens"], 76)
                self.assertEqual(n <= row["remaining_tokens"], n == 76)

    def test_chat_blocks_overflow_and_allows_exact_fit(self):
        # The user-facing output limit has an independent minimum of 128.
        desk = Mock(cfg=dict(native=False, max_tokens=128), job={}, lock=threading.RLock(),
                    prefs=dict(memory=False, searxng=""), cancel=threading.Event(), hosts=self.hosts)
        desk.status.return_value = dict(online=True, owned=True)
        desk.model_profiles.return_value = dict(mistral=dict(default="high"))
        desk.db.history.return_value = []
        desk.db.commit_turn.return_value = {}
        desk.generate.return_value = (dict(text="모의 응답"), 0.2)
        with patch.object(model_hosts, "_request", side_effect=self.request), \
                patch("center.AutoTools") as tools:
            tools.return_value.run.return_value = dict(context="", references=[])
            with self.assertRaisesRegex(ValueError, "문맥"):
                Desk.chat(desk, "mistral", dict(question="질문"))
            desk.generate.assert_not_called()
            self.used = 1048576 - 128
            Desk.chat(desk, "mistral", dict(question="질문"))
            desk.generate.assert_called_once()

    def test_context_requires_valid_service_and_positive_integer(self):
        with patch.object(model_hosts, "_request", side_effect=self.request):
            for invalid in (True, -1, 0, "1048576"):
                self.info["context"] = invalid
                self.assertNotIn("context_length", model_hosts._probe("mistral"))
            self.info.update(context=1048576, context_length=4096)
            self.assertEqual(model_hosts._probe("mistral")["context_length"], 4096)
            self.info.update(service="other")
            with self.assertRaises(RuntimeError):
                model_hosts._probe("mistral")
