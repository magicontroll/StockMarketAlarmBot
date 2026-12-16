import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

import requests

import bot


def response(status, body):
    return Mock(status_code=status, json=Mock(return_value=body))


class TelegramTests(unittest.TestCase):
    def test_manual_check_calls_get_chat_only_and_hides_errors(self):
        settings = {"TELEGRAM_TOKEN": "fake-key", "TELEGRAM_CHAT_ID": "4567"}
        for reply, expected in (
            (response(200, {"ok": True, "result": {"id": 4567}}), 0),
            (response(200, {"ok": True, "result": {"id": 7654}}), 1),
            (response(401, {"description": "fake-key 4567"}), 1),
            (response(200, []), 1),
        ):
            out = StringIO()
            with (
                self.subTest(reply=reply),
                patch.dict("os.environ", settings),
                patch("sys.argv", ["bot.py", "--check-telegram"]),
                patch("requests.post", return_value=reply) as post,
                patch("bot.load_history", side_effect=AssertionError("Unexpected scan")),
                redirect_stdout(out), redirect_stderr(out),
            ):
                self.assertEqual(bot.main(), expected)
                self.assertEqual(post.call_count, 1)
                self.assertTrue(post.call_args.args[0].endswith("/getChat"))
                self.assertNotIn("fake-key", out.getvalue())
                self.assertNotIn("4567", out.getvalue())

    def test_uncertain_delivery_is_not_retried_or_logged_with_token(self):
        with patch("requests.post", side_effect=requests.Timeout("fake-key 4567")) as post:
            with self.assertRaises(ValueError) as error:
                bot.send_telegram("sample", "fake-key", "4567")
            self.assertNotIn("fake-key", str(error.exception))
            self.assertNotIn("4567", str(error.exception))
            self.assertEqual(post.call_count, 1)

    def test_rate_limit_respects_bounded_retry_after(self):
        limited = response(429, {"ok": False, "parameters": {"retry_after": 3}})
        sent = response(200, {"ok": True, "result": {"chat": {"id": 4567}}})
        with patch("requests.post", side_effect=[limited, sent]) as post, patch("bot.sleep") as wait:
            bot.send_telegram("sample", "fake-key", "4567")
            wait.assert_called_once_with(3)
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.kwargs["json"], {"chat_id": "4567", "text": "sample"})

    def test_unavailable_chat_check_can_be_retried(self):
        valid = response(200, {"ok": True, "result": {"id": 4567}})
        with patch("requests.post", side_effect=[response(503, {}), valid]), patch("bot.sleep") as wait:
            bot.telegram_request("getChat", "fake-key", {"chat_id": "4567"}, "check")
            wait.assert_called_once_with(2)
