import argparse
import os
import sqlite3
import sys
from datetime import date, datetime, time, timedelta, timezone
from math import isfinite
from pathlib import Path
from statistics import fmean
from time import sleep

from delivery import Rejected, open_ledger
from strategy import Analysis, Candle, SignalLevel, analyze, classify_signal


SYMBOLS_PATH = Path(__file__).with_name("symbols.txt")
ISTANBUL_TIME = timezone(timedelta(hours=3))
SCAN_TIME = time(18, 35)
COMPARISON_HORIZON = 5
OHLCV = ["Open", "High", "Low", "Close", "Volume"]


class HistoryUnavailable(ValueError):
    """Temporary download failure or a missing daily close."""


def load_history(symbol: str, period: str) -> list[Candle]:
    import pandas as pd
    import yfinance as yf

    try:
        frame = yf.download(
            symbol, period=period, interval="1d", auto_adjust=False,
            ignore_tz=True, multi_level_index=False, progress=False, timeout=15,
        )
    except Exception as error:
        raise HistoryUnavailable(f"Yahoo Finance verisi alınamadı ({type(error).__name__}).") from error

    if frame is None or frame.empty:
        raise HistoryUnavailable("Yahoo Finance mum verisi dönmedi.")
    if not frame.columns.is_unique or not set(OHLCV).issubset(frame.columns):
        raise ValueError("Yahoo Finance sütunları eksik veya tekrarlı.")
    if not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans:
        raise ValueError("Yahoo Finance tarihleri geçersiz.")
    if frame.index.tz is not None:
        frame = frame.tz_convert(ISTANBUL_TIME)
    if not frame.index.normalize().is_unique:
        raise ValueError("Yahoo Finance verisinin sütunları veya tarihleri geçersiz.")

    candles = []
    numeric = frame[OHLCV].apply(pd.to_numeric, errors="coerce").astype(float)
    for timestamp, opening, high, low, closing, volume in numeric.sort_index().itertuples(name=None):
        if not all(isfinite(value) and value > 0 for value in (opening, high, low, closing)):
            raise ValueError(f"{timestamp.date()} için fiyat verisi eksik veya geçersiz.")
        if not low <= min(opening, closing) <= max(opening, closing) <= high:
            raise ValueError(f"{timestamp.date()} için mum fiyatları tutarsız.")
        valid_volume = volume if isfinite(volume) and volume > 0 else None
        candles.append(Candle(timestamp.date(), opening, high, low, closing, valid_volume))
    return candles


def load_daily_close(symbol: str, now: datetime) -> list[Candle]:
    for delay in (5, 15, 0):
        try:
            candles = closed_candles(load_history(symbol, "6mo"), now)
            if not candles or candles[-1].day != now.date():
                raise HistoryUnavailable(f"{now.date()} tarihli kapanış henüz yok.")
            return candles
        except HistoryUnavailable as error:
            if not delay:
                raise
            print(f"{symbol}: {error} {delay} saniye sonra tekrar denenecek.")
            sleep(delay)


def closed_candles(candles: list[Candle], now: datetime) -> list[Candle]:
    local_now = now.astimezone(ISTANBUL_TIME)
    cutoff = local_now.date()
    if local_now.time() < SCAN_TIME:
        cutoff -= timedelta(days=1)
    return [candle for candle in candles if candle.day <= cutoff and candle.day.weekday() < 5]


# Full-day closures only. Half days still have a daily close.
# https://borsaistanbul.com/resmi-tatil-gunleri
FIXED_CLOSURES = {(1, 1), (4, 23), (5, 1), (5, 19), (7, 15), (8, 30), (10, 29)}
MOVING_CLOSURES = {
    2026: {(3, 20), (3, 21), (3, 22), (5, 27), (5, 28), (5, 29), (5, 30)},
    2027: {(3, 9), (3, 10), (3, 11), (5, 16), (5, 17), (5, 18), (5, 19)},
}


def is_market_closed(day: date) -> bool:
    month_day = (day.month, day.day)
    return (
        day.weekday() >= 5
        or month_day in FIXED_CLOSURES
        or month_day in MOVING_CLOSURES.get(day.year, set())
    )


def format_alert(symbol: str, candle: Candle, result: Analysis, level: SignalLevel) -> str:
    if level is SignalLevel.RADAR:
        momentum = "düşüş serisi 5 muma ulaştı (Stoch RSI dönüşü bekleniyor)."
    elif level is SignalLevel.WATCH:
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

    for attempt in range(2):
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{token}/{method}",
                json=payload, timeout=30, allow_redirects=False,
            )
        except requests.RequestException:
            # A timed-out send may already have reached the chat.
            if method == "getChat" and attempt == 0:
                sleep(2)
                continue
            raise ValueError(f"{error_message} Bağlantı hatası.") from None

        status = response.status_code
        if method == "getChat" and status >= 500 and attempt == 0:
            sleep(2)
            continue
        if status in (400, 401, 403, 404):
            raise Rejected(f"{error_message} HTTP {status}")
        if status not in (200, 429):
            raise ValueError(f"{error_message} HTTP {status}")
        try:
            data = response.json()
        except ValueError:
            raise ValueError(f"{error_message} Geçersiz JSON yanıtı.") from None
        if not isinstance(data, dict):
            raise ValueError(f"{error_message} Geçersiz API yanıtı.")
        if status == 429 and attempt == 0:
            parameters = data.get("parameters")
            wait = parameters.get("retry_after") if isinstance(parameters, dict) else None
            if isinstance(wait, int) and 0 < wait <= 30:
                sleep(wait)
                continue
        if status == 429 and data.get("ok") is False:
            raise Rejected(f"{error_message} HTTP 429")
        if status != 200 or data.get("ok") is not True:
            raise ValueError(f"{error_message} HTTP {status}")

        result = data.get("result")
        if not isinstance(result, dict):
            raise ValueError(f"{error_message} Telegram sonucu eksik.")
        chat = result if method == "getChat" else result.get("chat")
        if not isinstance(chat, dict) or "id" not in chat:
            raise ValueError(f"{error_message} Hedef sohbet bilgisi eksik.")
        target = str(payload["chat_id"])
        if target.lstrip("-").isdigit() and str(chat["id"]) != target:
            raise ValueError("Telegram yanıtındaki sohbet hedefle uyuşmuyor.")
        return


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

    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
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
    scheduled = os.getenv("GITHUB_EVENT_NAME") == "schedule"
    backup = os.getenv("BIST_BACKUP_REQUEST", "")
    if backup and (backup != f"BIST backup {now.date()}" or now.time() < time(18, 45)):
        print("Yedek tarama isteği geçersiz veya zamanı geçmiş.", file=sys.stderr)
        return 1
    if not args.compare:
        if now.time() < SCAN_TIME:
            print(f"{now.isoformat()}: {SCAN_TIME:%H.%M} öncesinde günlük tarama yapılmadı.")
            return int(scheduled)
        if is_market_closed(now.date()):
            print(f"{now.date()}: Piyasa kapalı.")
            return 0
        if now.year not in MOVING_CLOSURES:
            print(f"Uyarı: {now.year} için değişken tatiller takvime eklenmeli.", file=sys.stderr)

    live = not (args.dry_run or args.compare)
    if live and not (token and chat_id):
        parser.error("Telegram için TELEGRAM_TOKEN ve TELEGRAM_CHAT_ID gerekli. Önizleme için --dry-run kullanın.")

    if args.compare:
        print("Fiyat değişimi: Sinyalden sonraki normal açılıştan beşinci seans kapanışına, masraflar hariç.")

    symbols = dict.fromkeys(SYMBOLS_PATH.read_text(encoding="utf-8-sig").upper().split())
    if not symbols:
        print("Takip listesi boş.", file=sys.stderr)
        return 1
    if live:
        try:
            ledger = open_ledger(now.date())
        except (ValueError, sqlite3.Error, OSError):
            print("Bildirim kaydı okunamadı. Gönderim durduruldu.", file=sys.stderr)
            return 1
        if (scheduled or backup) and ledger.complete:
            print(f"{now.date()} taraması zaten tamamlandı.")
            return 0
    print(f"Tarama başlangıcı {now.isoformat()}, sembol sayısı {len(symbols)}")
    failed_symbols: list[str] = []
    for symbol in symbols:
        try:
            if args.compare:
                candles = closed_candles(load_history(symbol, "2y"), now)
                if not candles:
                    raise ValueError("Karşılaştırma için kapanmış mum yok.")
                print_comparison(symbol, candles, analyze(candles))
                continue

            candles = load_daily_close(symbol, now)
            latest = analyze(candles)[-1]
            candle = candles[-1]
            level = classify_signal(candle, latest)
            if level is not None:
                message = format_alert(symbol, candle, latest, level)
                if live:
                    if datetime.now(ISTANBUL_TIME).date() != now.date():
                        raise ValueError("İşlem günü değişti, bildirim durduruldu.")
                    sent = ledger.deliver(symbol, level, lambda: send_telegram(message, token, chat_id))
                    print(f"{symbol}: " + ("Telegram bildirimi gönderildi." if sent else "Daha önce gönderildi."))
                else:
                    print(message)
            elif latest.volume_ratio is None and len(candles) >= 21:
                raise ValueError("Son 21 mumda eksik veya geçersiz hacim var.")
            elif None in (latest.k, latest.d, latest.bollinger_middle, latest.volume_ratio):
                print(f"{symbol}: Gösterge için yeterli veri yok.")
                if live and len(candles) < 32:
                    failed_symbols.append(symbol.removesuffix(".IS"))
            else:
                print(f"{symbol}: Yeni bildirim koşulu oluşmadı.")
        except ModuleNotFoundError as error:
            print(f"Eksik Python paketi: {error.name}. requirements.txt dosyasını yükleyin.", file=sys.stderr)
            return 1
        except (sqlite3.Error, OSError):
            print("Yerel bildirim kaydına erişilemedi.", file=sys.stderr)
            return 1
        except ValueError as error:
            print(f"{symbol}: {error}", file=sys.stderr)
            failed_symbols.append(symbol.removesuffix(".IS"))

    failed = bool(failed_symbols)
    if live and failed and backup:
        warning = f"Uyarı · {now.date():%d.%m.%Y} taramasında hata oluştu: {', '.join(failed_symbols)}"
        try:
            send_telegram(warning, token, chat_id)
        except ValueError:
            print("Hata bildirimi Telegram'a gönderilemedi.", file=sys.stderr)
    elif live and not failed:
        try:
            ledger.finish()
        except (ValueError, sqlite3.Error, OSError) as error:
            print(f"Tarama tamamlanamadı. {error}", file=sys.stderr)
            return 1
        print(f"{now.date()} taraması tamamlandı.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
