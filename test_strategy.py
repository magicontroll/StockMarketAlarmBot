import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from random import Random
from unittest.mock import patch


class StrategyTests(unittest.TestCase):
    def test_heikin_ashi_uses_previous_ha_open_and_close(self):
        from strategy import Candle, analyze

        # HA opens: 11, 11.25, 10.875. HA closes: 11.5, 10.5, 11.
        candles = [
            Candle(date(2026, 12, 1), 10, 15, 9, 12, 100),
            Candle(date(2026, 12, 2), 12, 12, 8, 10, 100),
            Candle(date(2026, 12, 3), 11, 12, 10, 11, 100),
        ]
        self.assertEqual([row.red for row in analyze(candles)], [False, True, False])

    def test_stoch_rsi_warmup_and_smoothing_against_reference(self):
        from strategy import stochastic_rsi

        # Reference computed with seeded pandas ewm(alpha=1/14) and rolling windows.
        closes = [Random(seed).uniform(30, 140) for seed in range(33)]
        k, d = stochastic_rsi(closes)
        self.assertEqual(k[:29], [None] * 29)
        self.assertEqual(d[:31], [None] * 31)
        self.assertAlmostEqual(k[29], 44.6723543766)
        self.assertAlmostEqual(d[31], 40.9075263428)
        self.assertAlmostEqual(d[32], 33.4153663723)
        self.assertEqual(stochastic_rsi([100] * 40), ([None] * 40, [None] * 40))

    def test_equality_resets_the_cross_and_repeated_turns_do_not_repeat_alerts(self):
        from strategy import detect_turns

        k = [10] * 5 + [20, 12, 23, 10, 20, 21, 19, 23]
        turns = detect_turns([True] * len(k), k, [12] * len(k))
        self.assertEqual([i for i, turn in enumerate(turns) if turn.crossover], [5])
        self.assertEqual([i for i, turn in enumerate(turns) if turn.confirmed], [10])

    def test_crossover_and_confirmation_are_separate_events(self):
        from strategy import detect_turns

        red = [True] * 5 + [False] * 4
        k = [None] * 4 + [10, 14, 21, 18, 22]
        d = [None] * 4 + [12, 12, 16, 16, 17]

        turns = detect_turns(red, k, d)

        self.assertEqual([i for i, turn in enumerate(turns) if turn.crossover], [5])
        self.assertEqual([i for i, turn in enumerate(turns) if turn.confirmed], [6])
        self.assertEqual(turns[6].red_streak, 5)

    def test_short_or_expired_red_streak_cannot_confirm(self):
        from strategy import detect_turns

        for red_count, waiting in ((4, 0), (5, 3)):
            with self.subTest(red_count=red_count, waiting=waiting):
                red = [True] * red_count + [False] * (waiting + 2)
                k = [10] * (len(red) - 2) + [14, 21]
                d = [12] * len(red)
                self.assertFalse(any(turn.confirmed for turn in detect_turns(red, k, d)))

    def test_crossover_before_fifth_red_candle_does_not_arm_setup(self):
        from strategy import detect_turns

        turns = detect_turns(
            [True] * 5 + [False],
            [None, None, 10, 10, 14, 23],
            [None, None, 12, 12, 12, 15],
        )
        self.assertFalse(any(turn.crossover or turn.confirmed for turn in turns))

    def test_wilder_rsi_starts_with_average_of_first_changes(self):
        from strategy import wilder_rsi

        rsi = wilder_rsi([10, 12, 11, 14, 13], 3)

        self.assertEqual(rsi[:3], [None, None, None])
        self.assertAlmostEqual(rsi[3], 83.3333333333)
        self.assertAlmostEqual(rsi[4], 66.6666666667)

    def test_context_uses_normal_closes_and_previous_volumes(self):
        from strategy import Candle, analyze

        candles = [
            Candle(date(2026, 1, 1) + timedelta(days=i), 40, 60, 20, 50, 100)
            for i in range(20)
        ]
        candles.append(Candle(date(2026, 1, 21), 40, 70, 20, 60, 250))

        latest = analyze(candles)[-1]

        self.assertEqual(latest.bollinger_middle, 50.5)
        self.assertEqual(latest.volume_ratio, 2.5)
        self.assertIsNone(latest.k)

    def test_signal_level_requires_momentum_and_supporting_evidence(self):
        from strategy import Analysis, Candle, SignalLevel, Turn, classify_signal

        candle = Candle(date(2026, 8, 5), 100, 105, 95, 100, 1000)
        cases = (
            (Turn(7, True, False), 98, 1.30, SignalLevel.WATCH),
            (Turn(7, False, True), 102, 1.15, SignalLevel.POSITIVE),
            (Turn(7, False, True), 98, 0.90, SignalLevel.POSITIVE),
            (Turn(7, False, True), 98, 1.00, SignalLevel.STRONG),
            (Turn(7, False, True), 100, 0.90, None),
            (Turn(7, False, True), 98, None, None),
            (Turn(7, False, False), 98, 1.30, None),
        )
        for turn, middle, volume_ratio, expected in cases:
            with self.subTest(turn=turn, middle=middle, volume_ratio=volume_ratio):
                result = Analysis(False, 19 if turn.crossover else 38, 12, middle, volume_ratio, turn)
                self.assertEqual(classify_signal(candle, result), expected)

    def test_comparison_uses_next_normal_open_and_fifth_close(self):
        from bot import forward_moves
        from strategy import Candle

        candles = [
            Candle(date(2026, 1, 1) + timedelta(days=i), 50 if i == 0 else 100,
                   120, 40, 110 if i == 5 else 100, 500)
            for i in range(6)
        ]

        moves = forward_moves(candles)

        self.assertAlmostEqual(moves[0], 10.0)
        self.assertEqual(moves[1:], [None] * 5)

    def test_incomplete_and_future_candles_are_excluded(self):
        from bot import closed_candles
        from strategy import Candle

        candles = [Candle(date(2026, 8, day), 10, 11, 9, 10, 100) for day in (4, 5, 6)]
        before_close = datetime(2026, 8, 5, 15, 34, tzinfo=timezone.utc)
        after_close = datetime(2026, 8, 5, 15, 35, tzinfo=timezone.utc)

        self.assertEqual(closed_candles(candles, before_close), candles[:1])
        self.assertEqual(closed_candles(candles, after_close), candles[:2])

    def test_synthetic_ohlcv_produces_preview_and_historical_comparison(self):
        import bot
        from strategy import Candle

        rng = Random(19)
        prices = [100.0]
        for _ in range(139):
            prices.append(prices[-1] + rng.randrange(-8, 9) / 4)
        start = date(2026, 1, 1)
        days = [start + timedelta(days=offset) for offset in range(210)]
        weekdays = [day for day in days if day.weekday() < 5]
        candles = [
            Candle(day, price, price + 1, price - 1, price, 1000)
            for day, price in zip(weekdays, prices)
        ]

        previews = (
            ("--dry-run", candles[124].day, "İzlemeye alındı", 6),
            ("--dry-run", candles[125].day, "Olumlu teknik sinyal", 7),
            ("--compare", candles[-1].day, None, None),
        )
        for mode, today, label, red_count in previews:
            with self.subTest(mode=mode, day=today):
                output = StringIO()
                run_time = datetime.combine(today, bot.SCAN_TIME, tzinfo=bot.ISTANBUL_TIME)
                with (
                    patch("sys.argv", ["bot.py", mode]),
                    patch("bot.datetime", wraps=datetime) as clock,
                    patch("bot.SYMBOLS_PATH") as symbols_path,
                    patch("bot.load_history", return_value=candles),
                    patch("bot.send_telegram", side_effect=AssertionError("Unexpected live notification")),
                    redirect_stdout(output),
                ):
                    clock.now.return_value = run_time
                    symbols_path.read_text.return_value = "ORNEK.IS\nORNEK.IS\n"
                    self.assertEqual(bot.main(), 0)
                if mode == "--dry-run":
                    self.assertEqual(output.getvalue().count(f"{red_count} kırmızı Heikin Ashi mumu"), 1)
                    self.assertIn(label, output.getvalue())
                    self.assertIn("Hacim: Önceki 20 mum ortalamasının 1.00 katı", output.getvalue())
                    if today == candles[125].day:
                        self.assertIn("Stoch RSI K: 20.1 · D: 7.4", output.getvalue())
                        self.assertIn("Normal kapanış: 106.00 TL · Bollinger orta bandı: 107.41 TL", output.getvalue())
                else:
                    self.assertIn("Kesişim sonrası alt bölgeden çıkış: 1 olay, 1 ölçüm", output.getvalue())
                    self.assertIn("İzlemeye alındı: 1 olay, 1 ölçüm", output.getvalue())
                    self.assertIn("Olumlu teknik sinyal: 1 olay, 1 ölçüm", output.getvalue())
                    self.assertIn("Güçlü teknik sinyal: 0 olay", output.getvalue())
