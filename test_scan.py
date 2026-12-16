import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime
from io import StringIO
from unittest.mock import patch

import pandas as pd

import bot
from strategy import Candle


NOW = datetime(2026, 12, 16, 18, 35, tzinfo=bot.ISTANBUL_TIME)
TODAY = Candle(NOW.date(), 10, 11, 9, 10, 100)
PREVIOUS = Candle(date(2026, 12, 15), 10, 11, 9, 10, 100)


class ScanTests(unittest.TestCase):
    def run_preview(self, when=NOW, symbols="ONE.IS"):
        with (
            patch("sys.argv", ["bot.py", "--dry-run"]),
            patch("bot.datetime", wraps=datetime) as clock,
            patch("bot.SYMBOLS_PATH") as path,
            patch("bot.send_telegram", side_effect=AssertionError("Live message")),
            redirect_stdout(StringIO()), redirect_stderr(StringIO()),
        ):
            clock.now.return_value = when
            path.read_text.return_value = symbols
            return bot.main()

    def test_rejects_invalid_or_duplicated_calendar_dates(self):
        for dates in ([None], ["2026-12-16 11:00", "2026-12-16 14:00"]):
            frame = pd.DataFrame([[10, 11, 9, 10, 100]] * len(dates),
                                 columns=bot.OHLCV, index=pd.to_datetime(dates))
            with self.subTest(dates=dates), patch("yfinance.download", return_value=frame):
                with self.assertRaises(ValueError):
                    bot.load_history("ONE.IS", "6mo")

    def test_missing_volume_and_bad_prices_are_handled(self):
        frame = pd.DataFrame([[10, 11, 9, 10, pd.NA]], columns=bot.OHLCV,
                             index=pd.to_datetime(["2026-12-16"]))
        with patch("yfinance.download", return_value=frame):
            self.assertIsNone(bot.load_history("ONE.IS", "6mo")[0].volume)
            for price in (pd.NA, "invalid", float("inf"), 12):
                frame["Close"] = price
                with self.subTest(price=price), self.assertRaises(ValueError):
                    bot.load_history("ONE.IS", "6mo")

    def test_late_data_and_temporary_outage_recover(self):
        with (
            patch("bot.load_history", side_effect=[bot.HistoryUnavailable(), [PREVIOUS], [TODAY]]),
            patch("bot.sleep") as wait,
            redirect_stdout(StringIO()),
        ):
            self.assertEqual(bot.load_daily_close("ONE.IS", NOW), [TODAY])
            self.assertEqual(wait.call_count, 2)

    def test_stale_symbol_fails_run_but_next_symbol_is_checked(self):
        with (
            patch("bot.load_history", side_effect=[[PREVIOUS]] * 3 + [[TODAY]]) as load,
            patch("bot.sleep"),
            patch("bot.analyze", wraps=bot.analyze) as analyze,
        ):
            self.assertEqual(self.run_preview(symbols="ONE.IS one.is TWO.IS"), 1)
            self.assertEqual(load.call_count, 4)
            analyze.assert_called_once_with([TODAY])

    def test_weekend_full_holiday_and_half_day(self):
        with patch("bot.load_history", return_value=[TODAY]) as load:
            for month, day in ((12, 19), (10, 29), (5, 28)):
                self.assertEqual(self.run_preview(NOW.replace(month=month, day=day)), 0)
            load.assert_not_called()
        for month, day in ((3, 19), (5, 26), (10, 28)):
            self.assertFalse(bot.is_market_closed(date(2026, month, day)))

    def test_empty_watchlist_and_missed_schedule_cannot_pass_silently(self):
        self.assertEqual(self.run_preview(symbols=" "), 1)
        with patch.dict("os.environ", GITHUB_EVENT_NAME="schedule"):
            self.assertEqual(self.run_preview(NOW.replace(hour=2)), 1)
        with patch.dict("os.environ", GITHUB_EVENT_NAME="workflow_dispatch"):
            self.assertEqual(self.run_preview(NOW.replace(hour=2)), 0)
