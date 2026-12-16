import base64
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import bot
from delivery import Ledger, LocalStore, Rejected, open_ledger
from strategy import Analysis, Candle, SignalLevel, Turn

WATCH = SignalLevel.WATCH
DAY = date(2026, 12, 17)
NOW = datetime(2026, 12, 17, 18, 35, tzinfo=bot.ISTANBUL_TIME)
BAR = Candle(DAY, 10, 11, 9, 10, 100)
ALERT = Analysis(False, 19, 15, 10, 1, Turn(6, True, False))
QUIET = Analysis(False, 19, 15, 10, 1, Turn(0, False, False))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite3"
        env = patch.dict(os.environ, {"GITHUB_REPOSITORY": "example/repo", "LEDGER_TOKEN": "private",
                                      "TELEGRAM_TOKEN": "fake", "TELEGRAM_CHAT_ID": "1234"})
        env.start()
        self.addCleanup(env.stop)

    def load(self, day=DAY):
        return Ledger(LocalStore(day.isoformat(), self.db))

    def test_restarts_preserve_per_day_symbol_and_level(self):
        send = Mock()
        self.assertTrue(self.load().deliver("ONE.IS", WATCH, send))
        self.assertFalse(self.load().deliver("one.is", WATCH, send))
        self.assertTrue(self.load().deliver("ONE.IS", SignalLevel.POSITIVE, send))
        self.assertTrue(self.load().deliver("TWO.IS", WATCH, send))
        self.assertTrue(self.load(date(2026, 12, 18)).deliver("ONE.IS", WATCH, send))
        self.assertEqual(send.call_count, 4)

    def test_concurrent_readers_cannot_both_send(self):
        first, stale = self.load(), self.load()
        send = Mock()
        first.deliver("ONE", WATCH, send)
        with self.assertRaises(ValueError):
            stale.deliver("ONE", WATCH, send)
        self.assertEqual(send.call_count, 1)

    def test_uncertain_delivery_blocks_fallback_even_after_restart(self):
        send = Mock(side_effect=ValueError("timeout"))
        with self.assertRaises(ValueError):
            self.load().deliver("ONE", WATCH, send)
        with self.assertRaises(ValueError):
            self.load().deliver("ONE", WATCH, send)
        with self.assertRaises(ValueError):
            self.load().finish()
        self.assertEqual(send.call_count, 1)

    def test_definite_rejection_releases_reservation(self):
        with patch("requests.post", return_value=Mock(status_code=403)):
            with self.assertRaises(Rejected):
                self.load().deliver("ONE", WATCH, lambda: bot.send_telegram("x", "test", "1234"))
        self.assertTrue(self.load().deliver("ONE", WATCH, Mock()))

    def test_failure_to_record_ack_does_not_duplicate(self):
        active = self.load()
        send = Mock()
        write = active.store.write

        def interrupt(content, version):
            if version is not None:
                raise ValueError("write unavailable")
            return write(content, version)

        with patch.object(active.store, "write", side_effect=interrupt):
            with self.assertRaises(ValueError):
                active.deliver("ONE", WATCH, send)
        with self.assertRaises(ValueError):
            self.load().deliver("ONE", WATCH, send)
        send.assert_called_once()

    def test_github_versions_and_secrets(self):
        def reply(code, body):
            return Mock(status_code=code, json=Mock(return_value=body))
        with patch("requests.request", side_effect=[
            reply(404, {}), reply(201, {"content": {"sha": "a"}}),
            reply(200, {"content": {"sha": "b"}}), reply(200, {"content": {"sha": "c"}}),
        ]) as request:
            ledger = open_ledger(DAY)
            ledger.deliver("ONE.IS", WATCH, Mock())
            ledger.finish()
            reads, *writes = request.call_args_list
            self.assertTrue(reads.args[1].endswith("/sessions/2026-12-17.json"))
            self.assertEqual(reads.kwargs["params"], {"ref": "bist-state"})
            docs = [w.kwargs["json"] for w in writes]
            self.assertEqual([doc.get("sha") for doc in docs], [None, "a", "b"])
            self.assertTrue(all(doc["branch"] == "bist-state" for doc in docs))
            content = base64.b64decode(docs[-1]["content"]).decode()
            self.assertTrue(json.loads(content)["complete"])
            for private in ("ONE.IS", "fake", "1234", "private"):
                self.assertNotIn(private, content)
        with patch("requests.request", return_value=reply(200, {"content": docs[-1]["content"], "sha": "c"})):
            self.assertTrue(open_ledger(DAY).complete)
            self.assertFalse(open_ledger(DAY).deliver("ONE.IS", WATCH, Mock()))

    def test_github_errors_prevent_untracked_sends(self):
        send = Mock()
        for error in (Mock(status_code=409), Mock(status_code=403), requests.Timeout("private")):
            with patch("requests.request", side_effect=[Mock(status_code=404), error]):
                with self.assertRaises(ValueError) as caught:
                    open_ledger(DAY).deliver("ONE", WATCH, send)
                self.assertNotIn("private", str(caught.exception))
        send.assert_not_called()
        with patch.dict(os.environ, GITHUB_ACTIONS="true", LEDGER_TOKEN=""):
            with self.assertRaises(ValueError):
                open_ledger(DAY)

    def run_scan(self, fetch, send, now=NOW, event="schedule", backup="", result=ALERT):
        with (
            patch.dict(os.environ, GITHUB_EVENT_NAME=event, BIST_BACKUP_REQUEST=backup),
            patch("sys.argv", ["bot.py"]), patch("bot.datetime", wraps=datetime) as clock,
            patch("bot.SYMBOLS_PATH") as path, patch("bot.open_ledger", side_effect=self.load),
            patch("bot.load_daily_close", fetch), patch("bot.analyze", return_value=[result]),
            patch("bot.send_telegram", send), redirect_stdout(StringIO()), redirect_stderr(StringIO()),
        ):
            clock.now.return_value = now
            path.read_text.return_value = "ONE.IS TWO.IS"
            return bot.main()

    def test_partial_failure_then_backup_then_delayed_primary(self):
        fetch = Mock(side_effect=[[BAR], ValueError("outage"), [BAR], [BAR]])
        send = Mock()
        self.assertEqual(self.run_scan(fetch, send), 1)
        self.assertFalse(self.load().complete)
        self.assertEqual(self.run_scan(fetch, send, NOW.replace(minute=45), "push", "BIST backup 2026-12-17"), 0)
        self.assertTrue(self.load().complete)
        self.assertEqual(self.run_scan(fetch, send, NOW.replace(hour=22)), 0)
        self.assertEqual(fetch.call_count, 4)
        self.assertEqual(send.call_count, 2)
        self.assertEqual([c.args[0].split()[0] for c in send.call_args_list], ["ONE", "TWO"])

    def test_quiet_day_is_complete_and_backup_does_no_work(self):
        fetch, send = Mock(return_value=[BAR]), Mock()
        self.assertEqual(self.run_scan(fetch, send, result=QUIET), 0)
        self.assertEqual(self.run_scan(fetch, send, NOW.replace(minute=45)), 0)
        self.assertEqual(fetch.call_count, 2)
        send.assert_not_called()

    def test_manual_repeat_shares_scheduled_reservations(self):
        fetch, send = Mock(return_value=[BAR]), Mock()
        self.assertEqual(self.run_scan(fetch, send), 0)
        self.assertEqual(self.run_scan(fetch, send, event="workflow_dispatch"), 0)
        self.assertEqual(send.call_count, 2)

    def test_early_and_stale_requests_do_not_send(self):
        fetch, send = Mock(), Mock()
        self.assertEqual(self.run_scan(fetch, send, NOW.replace(minute=34)), 1)
        self.assertEqual(self.run_scan(fetch, send, NOW, "push", "BIST backup 2026-12-17"), 1)
        self.assertEqual(self.run_scan(fetch, send, NOW.replace(minute=45), "push", "BIST backup 2026-12-16"), 1)
        fetch.assert_not_called()
        send.assert_not_called()
