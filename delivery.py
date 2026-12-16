"""Daily send reservations shared by primary, fallback and manual runs."""
import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import requests


STATE_BRANCH = "bist-state"


class Rejected(ValueError):
    """Telegram explicitly rejected the request before delivery."""


class GitHubStore:
    """Use the previous blob SHA as an optimistic lock. Never overwrite blindly."""

    def __init__(self, name):
        token = os.environ.get("LEDGER_TOKEN")
        repo = os.environ.get("GITHUB_REPOSITORY")
        if not token or not repo:
            raise ValueError("GitHub bildirim kaydı yapılandırılmamış.")
        self.url = f"https://api.github.com/repos/{repo}/contents/sessions/{name}.json"
        self.headers = {"Authorization": f"Bearer {token}", "Cache-Control": "no-cache"}

    def request(self, method, **kwargs):
        try:
            response = requests.request(method, self.url, headers=self.headers,
                                        timeout=20, allow_redirects=False, **kwargs)
            if method == "GET" and response.status_code == 404:
                return None
            if response.status_code not in (200, 201):
                raise ValueError(f"Bildirim kaydı güncellenemedi. HTTP {response.status_code}")
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Geçersiz GitHub yanıtı.")
            return data
        except requests.RequestException:
            raise ValueError("Bildirim kaydına erişilemedi.") from None

    def read(self):
        data = self.request("GET", params={"ref": STATE_BRANCH})
        if data is None:
            return None, None
        try:
            return base64.b64decode(data["content"]).decode(), data["sha"]
        except (KeyError, TypeError, ValueError):
            raise ValueError("Bildirim kaydı okunamadı.") from None

    def write(self, content, version):
        payload = {"branch": STATE_BRANCH, "message": "Update daily scan state",
                   "content": base64.b64encode(content.encode()).decode()}
        if version is not None:
            payload["sha"] = version
        data = self.request("PUT", json=payload)
        try:
            return data["content"]["sha"]
        except (KeyError, TypeError):
            raise ValueError("GitHub yazma işlemini doğrulamadı.") from None


class LocalStore:
    def __init__(self, name, path=Path(__file__).with_name(".bist.sqlite3")):
        self.name, self.path = name, path

    def read(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions (day TEXT PRIMARY KEY, data TEXT, rev INTEGER)")
            return db.execute("SELECT data, rev FROM sessions WHERE day=?", (self.name,)).fetchone() or (None, None)

    def write(self, content, version):
        with closing(sqlite3.connect(self.path)) as db, db:
            if version is None:
                result = db.execute("INSERT OR IGNORE INTO sessions VALUES (?, ?, 1)", (self.name, content))
            else:
                result = db.execute("UPDATE sessions SET data=?, rev=rev+1 WHERE day=? AND rev=?",
                                    (content, self.name, version))
            if result.rowcount != 1:
                raise ValueError("Bildirim kaydı başka bir işlem tarafından değiştirildi.")
            return (version or 0) + 1


def open_ledger(day):
    store = GitHubStore if os.getenv("GITHUB_ACTIONS") == "true" or os.getenv("LEDGER_TOKEN") else LocalStore
    return Ledger(store(day.isoformat()))


class Ledger:
    def __init__(self, store):
        self.store = store
        content, self.version = store.read()
        state = json.loads(content) if content is not None else {"complete": False, "signals": {}}
        if (not isinstance(state, dict) or not isinstance(state.get("complete"), bool)
                or not isinstance(state.get("signals"), dict)
                or any(v not in ("pending", "sent") for v in state["signals"].values())):
            raise ValueError("Bozuk bildirim kaydı.")
        self.signals = state["signals"]
        self.complete = state["complete"]
        if self.complete and "pending" in self.signals.values():
            raise ValueError("Tamamlanmış kayıtta belirsiz teslim var.")

    def save(self, signals, complete=False):
        content = json.dumps({"complete": complete, "signals": signals}, sort_keys=True) + "\n"
        self.version = self.store.write(content, self.version)
        self.signals, self.complete = signals, complete

    def deliver(self, symbol, level, send):
        # Each day has a separate document. Never store credentials or chat IDs.
        key = hashlib.sha256(f"{symbol.upper()}|{level.name}".encode()).hexdigest()
        if self.signals.get(key) == "sent":
            return False
        if key in self.signals:
            raise ValueError("Önceki teslim belirsiz. Telegram kontrol edilmeden tekrar gönderilmeyecek.")
        previous = self.signals
        self.save({**previous, key: "pending"})
        try:
            send()
        except Rejected:
            self.save(previous)
            raise
        # Timeouts, interruptions and uncertain responses leave the reservation in place.
        self.save({**previous, key: "sent"})
        return True

    def finish(self):
        if "pending" in self.signals.values():
            raise ValueError("Belirsiz teslim kaydı var. Telegram sohbetini kontrol edin.")
        if not self.complete:
            self.save(self.signals, complete=True)


if __name__ == "__main__":
    # A real round trip on an isolated test file, without Telegram access.
    probe = GitHubStore("healthcheck")
    _, revision = probe.read()
    marker = json.dumps({"run": os.environ["GITHUB_RUN_ID"], "attempt": os.environ["GITHUB_RUN_ATTEMPT"]})
    expected = probe.write(marker, revision)
    if probe.read() != (marker, expected):
        raise SystemExit("Bildirim kaydı doğrulanamadı.")
    print("GitHub durum kaydı doğrulandı.")
