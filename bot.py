import argparse
import os
import sys
from datetime import datetime, time, timedelta, timezone
from math import isfinite
from pathlib import Path
from statistics import fmean

from strategy import Analysis, Candle, SignalLevel, analyze, classify_signal


SYMBOLS_PATH = Path(__file__).with_name("symbols.txt")
ISTANBUL_TIME = timezone(timedelta(hours=3))
SCAN_TIME = time(18, 35)
COMPARISON_HORIZON = 5
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


def load_history(symbol: str, period: str) -> list[Candle]:
    import yfinance as yf

    try:
        frame = yf.download(
            symbol, period=period, interval="1d", auto_adjust=False,
            ignore_tz=True, multi_level_index=False, progress=False, timeout=15,
        )
    except Exception as error:
        raise ValueError(f"Yahoo Finance verisi alınamadı ({type(error).__name__}).") from error

    if frame is None or frame.empty:
        raise ValueError("Yahoo Finance mum verisi dönmedi.")
    if not set(OHLCV).issubset(frame.columns) or not frame.index.is_unique:
        raise ValueError("Yahoo Finance verisinin sütunları veya tarihleri geçersiz.")

    candles = []
    for timestamp, opening, high, low, closing, volume in frame[OHLCV].sort_index().itertuples(name=None):
        if not all(isfinite(value) and value > 0 for value in (opening, high, low, closing)):
            raise ValueError(f"{timestamp.date()} için fiyat verisi eksik veya geçersiz.")
        if not low <= min(opening, closing) <= max(opening, closing) <= high:
            raise ValueError(f"{timestamp.date()} için mum fiyatları tutarsız.")
        valid_volume = volume if isfinite(volume) and volume > 0 else None
        candles.append(Candle(timestamp.date(), opening, high, low, closing, valid_volume))
    return candles


def closed_candles(candles: list[Candle], now: datetime) -> list[Candle]:
    local_now = now.astimezone(ISTANBUL_TIME)
    cutoff = local_now.date()
    if local_now.time() < SCAN_TIME:
        cutoff -= timedelta(days=1)
    return [candle for candle in candles if candle.day <= cutoff]


def format_alert(symbol: str, candle: Candle, result: Analysis, level: SignalLevel) -> str:
    if level is SignalLevel.WATCH:
        momentum = "Stoch RSI K, D'yi alt bölgede yukarı kesti."
    else:
        momentum = "Stoch RSI K, kesişimden sonra 20'nin üzerine çıktı."

    middle = result.bollinger_middle
    if candle.close > middle:
        price_position = "orta bandın üstünde"
    elif candle.close < middle:
        price_position = "orta bandın altında"
    else:
        price_position = "orta bant seviyesinde"
    volume_status = "ortalama ve üzeri" if result.volume_ratio >= 1 else "ortalamanın altında"

    return (
        f"{symbol.removesuffix('.IS')} · {level} · Günlük · {candle.day:%d.%m.%Y}\n"
        f"{result.turn.red_streak} kırmızı Heikin Ashi mumu sonrası {momentum}\n"
        f"Stoch RSI K: {result.k:.1f} · D: {result.d:.1f}\n"
        f"Hacim: Önceki 20 mum ortalamasının {result.volume_ratio:.2f} katı ({volume_status})\n"
        f"Normal kapanış: {candle.close:.2f} TL · Bollinger orta bandı: {middle:.2f} TL ({price_position})"
    )


def telegram_request(method: str, token: str, payload: dict, error_message: str) -> None:
    import requests

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=payload,
            timeout=30,
        )
        response.raise_for_status()
        if not response.json().get("ok"):
            raise ValueError(error_message)
    except requests.RequestException as error:
        status = error.response.status_code if error.response is not None else "bağlantı hatası"
        raise ValueError(f"{error_message} ({status})") from None


def send_telegram(message: str, token: str, chat_id: str) -> None:
    telegram_request(
        "sendMessage", token, {"chat_id": chat_id, "text": message},
        "Telegram mesajı gönderilemedi.",
    )


def forward_moves(candles: list[Candle]) -> list[float | None]:
    moves: list[float | None] = [None] * len(candles)
    for index in range(len(candles) - COMPARISON_HORIZON):
        next_open = candles[index + 1].open
        future_close = candles[index + COMPARISON_HORIZON].close
        moves[index] = 100 * (future_close / next_open - 1)
    return moves


def print_comparison(symbol: str, candles: list[Candle], results: list[Analysis]) -> None:
    moves = forward_moves(candles)
    levels = [classify_signal(candle, result) for candle, result in zip(candles, results, strict=True)]
    variants = {
        "Son Heikin Ashi mumu kırmızı": [result.red for result in results],
        "Kesişim sonrası alt bölgeden çıkış": [result.turn.confirmed for result in results],
    }
    for level in SignalLevel:
        variants[level.value] = [actual is level for actual in levels]

    print(f"\n{symbol} · {candles[0].day} – {candles[-1].day} · {len(candles)} günlük mum")
    for name, events in variants.items():
        samples = [move for event, move in zip(events, moves, strict=True) if event and move is not None]
        average = f"{fmean(samples):+.2f}%" if samples else "—"
        print(f"  {name}: {sum(events)} olay, {len(samples)} ölçüm, ortalama fiyat değişimi {average}")


def main() -> int:
    parser = argparse.ArgumentParser(description="BIST günlük teknik gösterge takibi")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Bildirimleri sadece ekranda göster")
    mode.add_argument("--compare", action="store_true", help="Kuralları geçmiş günlük veride karşılaştır")
    mode.add_argument("--check-telegram", action="store_true", help="Telegram bağlantısını ve sohbeti doğrula")
    args = parser.parse_args()

    token, chat_id = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if args.check_telegram:
        if not (token and chat_id):
            parser.error("Telegram kontrolü için TELEGRAM_TOKEN ve TELEGRAM_CHAT_ID gerekli.")
        try:
            telegram_request("getChat", token, {"chat_id": chat_id}, "Telegram sohbeti doğrulanamadı.")
        except ValueError as error:
            print(error, file=sys.stderr)
            return 1
        print("Telegram bağlantısı ve hedef sohbet doğrulandı.")
        return 0

    now = datetime.now(ISTANBUL_TIME)
    if not args.compare and (now.weekday() >= 5 or now.time() < SCAN_TIME):
        print(f"Günlük tarama hafta içi İstanbul saatiyle {SCAN_TIME:%H.%M} itibarıyla çalışır.")
        return 0

    live = not (args.dry_run or args.compare)
    if live and not (token and chat_id):
        parser.error("Telegram için TELEGRAM_TOKEN ve TELEGRAM_CHAT_ID gerekli. Önizleme için --dry-run kullanın.")

    if args.compare:
        print("Fiyat değişimi: Sinyalden sonraki normal açılıştan beşinci seans kapanışına, masraflar hariç.")

    symbols = dict.fromkeys(SYMBOLS_PATH.read_text(encoding="utf-8").split())
    failed = False
    for symbol in symbols:
        try:
            candles = closed_candles(load_history(symbol, "2y" if args.compare else "6mo"), now)
            if not candles or (not args.compare and candles[-1].day != now.date()):
                print(f"{symbol}: Güncel kapanmış mum yok.")
                continue

            results = analyze(candles)
            if args.compare:
                print_comparison(symbol, candles, results)
                continue

            latest = results[-1]
            candle = candles[-1]
            level = classify_signal(candle, latest)
            if level is not None:
                message = format_alert(symbol, candle, latest, level)
                if live:
                    send_telegram(message, token, chat_id)
                    print(f"{symbol}: Telegram bildirimi gönderildi.")
                else:
                    print(message)
            elif None in (latest.k, latest.d, latest.bollinger_middle, latest.volume_ratio):
                print(f"{symbol}: Gösterge için yeterli veri yok.")
            else:
                print(f"{symbol}: Yeni bildirim koşulu oluşmadı.")
        except ModuleNotFoundError as error:
            print(f"Eksik Python paketi: {error.name}. requirements.txt dosyasını yükleyin.", file=sys.stderr)
            return 1
        except ValueError as error:
            print(f"{symbol}: {error}", file=sys.stderr)
            failed = True

    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
