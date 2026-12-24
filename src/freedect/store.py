"""Journal d'appels, contacts et messages vocaux (SQLite et fichiers WAV)."""
import sqlite3
import time
from pathlib import Path

from .audio import RATE, write_wav


class Store:
    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder = folder
        self.db = sqlite3.connect(folder / "freedect.db", isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS calls (
                id INTEGER PRIMARY KEY, outgoing INTEGER, number TEXT, started REAL,
                outcome TEXT, seconds INTEGER, voicemail INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS contacts (number TEXT PRIMARY KEY, name TEXT);
        """)

    def name(self, number: str) -> str:
        row = self.db.execute("SELECT name FROM contacts WHERE number = ?", (number,)).fetchone()
        return row["name"] if row else ""

    def set_name(self, number: str, name: str) -> None:
        if name:
            self.db.execute("INSERT INTO contacts VALUES (?, ?) ON CONFLICT(number) DO UPDATE SET name = excluded.name",
                            (number, name[:60]))
        else:
            self.db.execute("DELETE FROM contacts WHERE number = ?", (number,))

    def add_call(self, outgoing: bool, number: str, seconds: int, outcome: str, message: bytes = b"") -> None:
        cur = self.db.execute(
            "INSERT INTO calls (outgoing, number, started, outcome, seconds, voicemail) VALUES (?, ?, ?, ?, ?, ?)",
            (outgoing, number, time.time(), outcome, seconds, len(message) // (2 * RATE)))
        if message:
            write_wav(self.voicemail(cur.lastrowid), message)

    def voicemail(self, call_id: int) -> Path:
        return self.folder / "messages" / f"{call_id}.wav"

    def delete_call(self, call_id: int) -> None:
        self.db.execute("DELETE FROM calls WHERE id = ?", (call_id,))
        self.voicemail(call_id).unlink(missing_ok=True)

    def history(self, limit: int = 50) -> list[dict]:
        rows = self.db.execute(
            "SELECT calls.*, contacts.name FROM calls LEFT JOIN contacts USING (number) ORDER BY id DESC LIMIT ?",
            (limit,))
        return [dict(r) for r in rows]
