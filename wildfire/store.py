"""SQLite digitiser record store (merged from Digidata)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path


class DataStore:
    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts_ns INTEGER NOT NULL,
                source TEXT NOT NULL,
                channel TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                sha256 TEXT NOT NULL
            )
            """
        )
        self.conn.commit()

    def append(self, source: str, channel: str, payload: dict) -> str:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        self.conn.execute(
            "INSERT INTO records (ts_ns, source, channel, payload_json, sha256) VALUES (?, ?, ?, ?, ?)",
            (time.monotonic_ns(), source, channel, encoded, digest),
        )
        self.conn.commit()
        return digest

    def recent(self, limit: int = 50) -> list[tuple]:
        cur = self.conn.execute(
            "SELECT id, ts_ns, source, channel, payload_json, sha256 FROM records ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return cur.fetchall()

    def close(self) -> None:
        self.conn.close()
