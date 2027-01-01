from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from itertools import pairwise
from statistics import fmean


MIN_RED_CANDLES = 5
MAX_CANDLES_AFTER_STREAK = 3
LOWER_STOCH_LEVEL = 20


@dataclass(frozen=True)
class Candle:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float | None


@dataclass(frozen=True)
class Turn:
    red_streak: int
    crossover: bool
    confirmed: bool
    radar: bool = False


@dataclass(frozen=True)
class Analysis:
    red: bool
    k: float | None
    d: float | None
    bollinger_middle: float | None
    volume_ratio: float | None
    turn: Turn


class SignalLevel(StrEnum):
    RADAR = "Radar (5 kırmızı mum)"
    WATCH = "İzlemeye alındı"
    POSITIVE = "Olumlu teknik sinyal"
    STRONG = "Güçlü teknik sinyal"


def classify_signal(candle: Candle, result: Analysis) -> SignalLevel | None:
    middle = result.bollinger_middle
    volume_ratio = result.volume_ratio
    if result.k is None or result.d is None or middle is None or volume_ratio is None:
        return None

    if result.turn.crossover:
        return SignalLevel.WATCH
    if result.turn.confirmed:
        price_support = candle.close > middle
        volume_support = volume_ratio >= 1
        if price_support and volume_support:
            return SignalLevel.STRONG
        if price_support or volume_support:
            return SignalLevel.POSITIVE
        return None
    if result.turn.radar:
        return SignalLevel.RADAR
    return None


def wilder_rsi(closes: list[float], length: int) -> list[float | None]:
    values: list[float | None] = [None] * len(closes)
    if len(closes) <= length:
        return values

    changes = [current - previous for previous, current in pairwise(closes)]
    gain = fmean(max(change, 0) for change in changes[:length])
    loss = fmean(max(-change, 0) for change in changes[:length])

    for index in range(length, len(closes)):
        if index > length:
            change = changes[index - 1]
            gain = (gain * (length - 1) + max(change, 0)) / length
            loss = (loss * (length - 1) + max(-change, 0)) / length
        if gain + loss > 0:
            values[index] = 100 * gain / (gain + loss)
    return values


def moving_average(values: list[float | None], length: int) -> list[float | None]:
    averages: list[float | None] = [None] * len(values)
    for index in range(length - 1, len(values)):
        window = [value for value in values[index - length + 1:index + 1] if value is not None]
        if len(window) == length:
            averages[index] = fmean(window)
    return averages


def stochastic_rsi(closes: list[float]) -> tuple[list[float | None], list[float | None]]:
    length = 14
    rsi = wilder_rsi(closes, length)
    raw: list[float | None] = [None] * len(closes)
    for index in range(2 * length - 1, len(closes)):
        window = [value for value in rsi[index - length + 1:index + 1] if value is not None]
        if len(window) != length:
            continue
        low, high = min(window), max(window)
        if high > low:
            raw[index] = 100 * (window[-1] - low) / (high - low)
    k = moving_average(raw, 3)
    return k, moving_average(k, 3)


def detect_turns(
    red: list[bool], k_line: list[float | None], d_line: list[float | None]
) -> list[Turn]:
    turns = []
    red_streak = candles_after_streak = 0
    cross_seen = cross_reported = confirmation_reported = False
    previous_k = previous_d = None

    for is_red, k, d in zip(red, k_line, d_line, strict=True):
        if is_red and candles_after_streak:
            red_streak = candles_after_streak = 0
            cross_seen = cross_reported = confirmation_reported = False
        if not is_red:
            candles_after_streak += 1

        crossover = confirmed = False
        active = red_streak >= MIN_RED_CANDLES and candles_after_streak <= MAX_CANDLES_AFTER_STREAK
        if active and None not in (previous_k, previous_d, k, d):
            if k <= d:
                cross_seen = False
            elif previous_k <= previous_d and k <= LOWER_STOCH_LEVEL:
                cross_seen = True
                crossover = not cross_reported
                cross_reported = True

            if cross_seen and not confirmation_reported and previous_k <= LOWER_STOCH_LEVEL < k:
                confirmed = confirmation_reported = True
        else:
            cross_seen = False

        radar = is_red and (red_streak + 1) == MIN_RED_CANDLES
        streak_value = red_streak if active else (MIN_RED_CANDLES if radar else 0)
        turns.append(Turn(streak_value, crossover, confirmed, radar))
        if is_red:
            red_streak += 1
        previous_k, previous_d = k, d

    return turns


def analyze(candles: list[Candle]) -> list[Analysis]:
    if not candles:
        return []

    ha_open = (candles[0].open + candles[0].close) / 2
    ha_closes = []
    red = []
    for candle in candles:
        ha_close = (candle.open + candle.high + candle.low + candle.close) / 4
        ha_closes.append(ha_close)
        red.append(ha_close < ha_open)
        ha_open = (ha_open + ha_close) / 2

    k_line, d_line = stochastic_rsi(ha_closes)
    turns = detect_turns(red, k_line, d_line)
    middle_band = moving_average([candle.close for candle in candles], 20)
    average_volume = moving_average([candle.volume for candle in candles], 20)
    results = []
    for index, candle in enumerate(candles):
        previous_average = average_volume[index - 1] if index else None
        volume_ratio = None
        if candle.volume is not None and previous_average:
            volume_ratio = candle.volume / previous_average
        results.append(Analysis(
            red[index], k_line[index], d_line[index], middle_band[index], volume_ratio, turns[index]
        ))
    return results
