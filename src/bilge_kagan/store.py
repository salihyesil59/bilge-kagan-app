"""Sohbet geçmişi (chats.sqlite). Mesajın data alanı arayüzün ve modelin ihtiyaç duyduğu ayrıntıları tutar."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from bilge_kagan.paths import home

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    updated REAL NOT NULL,
    plain INTEGER NOT NULL DEFAULT 0  -- 1: düz sohbet (sistem mesajı ve araç yok)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,      -- user | assistant
    content TEXT NOT NULL,
    data TEXT NOT NULL       -- JSON: reasoning, steps, sources, trace
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
"""


class Store:
    def __init__(self, path: Path | None = None):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path or home() / "chats.sqlite", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        if "plain" not in {r["name"] for r in self.conn.execute("PRAGMA table_info(chats)")}:  # düz sohbetten önceki dosya
            with self.conn:
                self.conn.execute("ALTER TABLE chats ADD COLUMN plain INTEGER NOT NULL DEFAULT 0")

    def _run(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock, self.conn:
            return self.conn.execute(sql, args)

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def chats(self) -> list[dict]:
        return [dict(r) for r in self._all("SELECT id, title, updated, plain FROM chats ORDER BY updated DESC")]

    def create(self, first_message: str, plain: bool = False) -> int:
        title = " ".join(first_message.split())
        title = title if len(title) <= 48 else title[:47].rstrip() + "…"
        return self._run(
            "INSERT INTO chats (title, updated, plain) VALUES (?, ?, ?)", (title, time.time(), int(plain))
        ).lastrowid

    def is_plain(self, chat_id: int) -> bool:
        rows = self._all("SELECT plain FROM chats WHERE id = ?", (chat_id,))
        return bool(rows and rows[0]["plain"])

    def rename(self, chat_id: int, title: str) -> None:
        self._run("UPDATE chats SET title = ? WHERE id = ?", (title.strip()[:120] or "Sohbet", chat_id))

    def delete(self, chat_id: int) -> None:
        self._run("DELETE FROM chats WHERE id = ?", (chat_id,))

    def messages(self, chat_id: int) -> list[dict]:
        rows = self._all("SELECT id, role, content, data FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,))
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def add(self, chat_id: int, role: str, content: str, data: dict | None = None) -> int:
        self._run("UPDATE chats SET updated = ? WHERE id = ?", (time.time(), chat_id))
        return self._run(
            "INSERT INTO messages (chat_id, role, content, data) VALUES (?, ?, ?, ?)",
            (chat_id, role, content, json.dumps(data or {}, ensure_ascii=False)),
        ).lastrowid

    def drop_last_answer(self, chat_id: int) -> str | None:
        """Yeniden üretmek için son cevabı ve sorusunu siler; sorunun metnini döndürür."""
        rows = self.messages(chat_id)
        last = next((m for m in reversed(rows) if m["role"] == "user"), None)
        if not last:
            return None
        self._run("DELETE FROM messages WHERE chat_id = ? AND id >= ?", (chat_id, last["id"]))
        return last["content"]

    def history(self, chat_id: int) -> tuple[list[list[dict]], list[dict]]:
        """Önceki turların model mesajları ve sohbetin kaynakları."""
        turns, sources = [], {}
        for m in self.messages(chat_id):
            if m["role"] == "assistant":
                turns.append(m["data"].get("trace") or [])
                sources.update({s["n"]: s for s in m["data"].get("sources", [])})
        return [t for t in turns if t], list(sources.values())
