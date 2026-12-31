"""Sohbet geçmişi (chats.sqlite). Mesajın data alanı arayüzün ve modelin ihtiyaç duyduğu ayrıntıları tutar."""

from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import sqlite3
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from bilge_kagan.paths import home

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    updated REAL NOT NULL,
    plain INTEGER NOT NULL DEFAULT 0,  -- 1: düz sohbet (sistem mesajı ve araç yok)
    docs TEXT NOT NULL DEFAULT '[]',   -- JSON: sohbetin sınırlandığı belgeler (kütüphanedeki yolları); boş: hepsi
    pinned INTEGER NOT NULL DEFAULT 0  -- 1: listenin üstünde durur
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    chat_id INTEGER NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,      -- user | assistant
    content TEXT NOT NULL,
    data TEXT NOT NULL       -- JSON: reasoning, steps, sources, trace
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
CREATE TABLE IF NOT EXISTS saved (  -- kullanıcının kaydettikleri: belge koleksiyonları ve hazır istemler
    kind TEXT NOT NULL,      -- collection | prompt
    name TEXT NOT NULL,
    data TEXT NOT NULL,      -- JSON: belge yolları ya da istemin metni
    PRIMARY KEY (kind, name)
);
CREATE TABLE IF NOT EXISTS decks (  -- bilgi kartı desteleri
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    docs TEXT NOT NULL       -- JSON: kartların hazırlandığı belgeler
);
CREATE TABLE IF NOT EXISTS cards (
    id INTEGER PRIMARY KEY,
    deck_id INTEGER NOT NULL REFERENCES decks(id) ON DELETE CASCADE,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    source TEXT NOT NULL,    -- JSON: dayandığı parça (chunk, title, path, page)
    box INTEGER NOT NULL DEFAULT 0,  -- art arda kaç kez bilindi
    due REAL NOT NULL DEFAULT 0      -- yeniden sorulacağı an
);
CREATE INDEX IF NOT EXISTS cards_deck ON cards(deck_id, id);
CREATE TABLE IF NOT EXISTS reviews (  -- gün gün çalışılan kartlar
    day TEXT PRIMARY KEY,    -- yerel tarih: 2026-12-31
    known INTEGER NOT NULL,
    missed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (  -- uzun belgelerin bölüm notları (bkz. Agent._note)
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE NOT NULL,
    text TEXT NOT NULL
);
"""


FOLD = str.maketrans("İIıÖöÜüÇçŞşĞğÂâÎîÛû", "iiioouuccssggaaiiuu")
INTERVALS = [1, 3, 7, 14, 30, 60, 120]  # gün: kart bilindikçe tekrar aralığı uzar
MAX_NOTES = 5000  # en eskiler silinir
SNIPPET = 40  # sohbet aramasında bulunan sözün iki yanında gösterilen karakter


def fold(text: str) -> str:
    """Aramada büyük/küçük harf ve Türkçe karakter ayrımını kaldırır; harflerin yeri değişmez."""
    return text.translate(FOLD).lower()


def _snippet(text: str, at: int, size: int) -> str:
    start, end = max(0, at - SNIPPET), at + size + SNIPPET
    return ("…" if start else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")


def _source_line(s: dict) -> str:
    if s["type"] == "web":
        return f"- [{s['n']}] {s['title']}: <{s['url']}>"
    page = f", s. {s['page']}" if s["page"] else ""
    return f"- [{s['n']}] {s['title']} ({s['path']}{page})"


def markdown(title: str, messages: list[dict]) -> str:
    """Sohbetin dışa aktarılan hâli: sorular, cevaplar ve cevapta geçen kaynaklar."""
    out = [f"# {title}"]
    for m in messages:
        out.append(f"## {'Soru' if m['role'] == 'user' else 'Cevap'}")
        out.append(m["content"] or m["data"].get("error", ""))
        used = {int(n) for n in re.findall(r"\[(\d{1,3})\]", m["content"])}
        sources = [_source_line(s) for s in m["data"].get("sources", []) if s["n"] in used]
        if sources:
            out += ["**Kaynaklar**", "\n".join(sources)]
    return "\n\n".join(out) + "\n"


def anki(cards: list[dict]) -> str:
    """Anki'nin içe aktarabildiği, sekmeyle ayrılmış metin."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerows([c["question"], c["answer"]] for c in cards)
    return "#separator:tab\n#html:false\n" + out.getvalue()


def read_cards(text: str) -> list[tuple[str, str]]:
    """Anki'nin metin dışa aktarımı ya da CSV: her satırın ilk iki sütunu soru ve cevaptır."""
    head, lines = {}, text.replace("\r\n", "\n").split("\n")
    while lines and (m := re.match(r"#([a-z ]+):(.*)", lines[0])):  # Anki'nin "#separator:tab" gibi satırları
        head[m.group(1)] = m.group(2).strip()
        lines.pop(0)
    names = {"tab": "\t", "comma": ",", "semicolon": ";", "pipe": "|", "space": " ", "colon": ":"}
    named = head.get("separator", "")
    first = next(filter(str.strip, lines), "")
    separator = names.get(named.lower(), named) or next((s for s in "\t;," if s in first), "\t")
    skipped = {int(v) - 1 for k, v in head.items() if k.endswith(" column") and v.isdigit()}  # etiket, deste adı…
    cards = []
    for row in csv.reader(io.StringIO("\n".join(lines), newline=""), delimiter=separator[0]):
        cells = [c for i, c in enumerate(row) if i not in skipped]
        if head.get("html") == "true":
            cells = [html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>|</div>|</p>", "\n", c))) for c in cells]
        cells = [re.sub(r"\[sound:[^\]]*\]", "", c).strip() for c in cells]
        if len(cells) > 1 and cells[0] and cells[1]:
            cards.append((cells[0][:1000], cells[1][:4000]))
    return cards


class Store:
    def __init__(self, path: Path | None = None):
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path or home() / "chats.sqlite", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.create_function("fold", 1, fold, deterministic=True)
        self._prepare()

    def _prepare(self) -> None:
        """Eksik tabloları ve sütunları ekler."""
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        existing = {r["name"] for r in self.conn.execute("PRAGMA table_info(chats)")}
        for column, kind in (
            ("plain", "INTEGER NOT NULL DEFAULT 0"),
            ("docs", "TEXT NOT NULL DEFAULT '[]'"),
            ("pinned", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in existing:  # eski dosya
                with self.conn:
                    self.conn.execute(f"ALTER TABLE chats ADD COLUMN {column} {kind}")

    def _run(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock, self.conn:
            return self.conn.execute(sql, args)

    def _all(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def backup(self, path: Path) -> None:
        """Bütün sohbetleri, desteleri, koleksiyonları ve istemleri tek dosyaya yazar."""
        tmp = path.with_name(path.name + ".tmp")
        tmp.unlink(missing_ok=True)
        copy = sqlite3.connect(tmp)
        try:
            with self.lock:
                self.conn.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # yanında -wal dosyası oluşmasın
        finally:
            copy.close()
        os.replace(tmp, path)

    def restore(self, path: Path, keep: Path) -> None:
        """Yedektekiler şimdikilerin yerine geçer; şimdikiler önce keep dosyasına yazılır."""
        file = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        source = sqlite3.connect(":memory:")  # path, keep dosyasının kendisi olabilir: önce belleğe alınır
        try:
            file.backup(source)
            file.close()
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            sound = source.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            if not sound or not {"chats", "messages"} <= tables:
                raise ValueError("Bu dosya bir Bilge Kağan yedeği değil ya da bozuk.")
            self.backup(keep)
            with self.lock:
                source.backup(self.conn)
                self._prepare()
        except sqlite3.DatabaseError as e:
            raise ValueError("Bu dosya bir Bilge Kağan yedeği değil ya da bozuk.") from e
        finally:
            file.close()
            source.close()

    def chats(self) -> list[dict]:
        rows = self._all("SELECT id, title, updated, plain, pinned FROM chats ORDER BY pinned DESC, updated DESC")
        return [dict(r) for r in rows]

    def search(self, query: str) -> list[dict]:
        """Başlığında ya da mesajlarında geçen sohbetler; mesajda geçiyorsa snippet o yerin metnidir."""
        wanted, found = fold(query.strip()), []
        for chat in self.chats():
            rows = self._all(
                "SELECT content FROM messages WHERE chat_id = ? AND instr(fold(content), ?) ORDER BY id LIMIT 1",
                (chat["id"], wanted),
            )
            if rows:
                text = rows[0]["content"]
                found.append({**chat, "snippet": _snippet(text, fold(text).index(wanted), len(wanted))})
            elif wanted in fold(chat["title"]):
                found.append(chat)
        return found

    def create(self, first_message: str, plain: bool = False, docs: list[str] | None = None) -> int:
        title = " ".join(first_message.split())
        title = title if len(title) <= 48 else title[:47].rstrip() + "…"
        return self._run(
            "INSERT INTO chats (title, updated, plain, docs) VALUES (?, ?, ?, ?)",
            (title, time.time(), int(plain), json.dumps(docs or [], ensure_ascii=False)),
        ).lastrowid

    def copy(self, chat_id: int, answers: int) -> int:
        """Sohbetin ilk answers cevabına kadarki kısmıyla yeni bir sohbet açar."""
        title = self.title(chat_id)
        kept, left = [], answers
        for m in self.messages(chat_id):
            if not left:
                break
            kept.append(m)
            left -= m["role"] == "assistant"
        if left or not kept:
            raise ValueError("Bu cevap sohbette bulunamadı.")
        new = self.create(title, self.is_plain(chat_id), self.docs(chat_id))
        self.rename(new, f"{title[:112]} (kopya)")
        for m in kept:
            self.add(new, m["role"], m["content"], m["data"])
        return new

    def is_plain(self, chat_id: int) -> bool:
        rows = self._all("SELECT plain FROM chats WHERE id = ?", (chat_id,))
        return bool(rows and rows[0]["plain"])

    def title(self, chat_id: int) -> str:
        rows = self._all("SELECT title FROM chats WHERE id = ?", (chat_id,))
        if not rows:
            raise KeyError(chat_id)
        return rows[0]["title"]

    def docs(self, chat_id: int) -> list[str]:
        rows = self._all("SELECT docs FROM chats WHERE id = ?", (chat_id,))
        return json.loads(rows[0]["docs"]) if rows else []

    def set_docs(self, chat_id: int, docs: list[str]) -> None:
        self._run("UPDATE chats SET docs = ? WHERE id = ?", (json.dumps(docs, ensure_ascii=False), chat_id))

    def pin(self, chat_id: int, pinned: bool) -> None:
        self._run("UPDATE chats SET pinned = ? WHERE id = ?", (int(pinned), chat_id))

    def rename(self, chat_id: int, title: str) -> None:
        self._run("UPDATE chats SET title = ? WHERE id = ?", (title.strip()[:120] or "Sohbet", chat_id))

    def delete(self, chat_id: int) -> None:
        self._run("DELETE FROM chats WHERE id = ?", (chat_id,))

    def saved(self, kind: str) -> list[dict]:
        rows = self._all("SELECT name, data FROM saved WHERE kind = ?", (kind,))
        return sorted(({"name": r["name"], "data": json.loads(r["data"])} for r in rows), key=lambda s: fold(s["name"]))

    def save(self, kind: str, name: str, data: list[str] | str) -> None:
        """Aynı adla kaydedilenin yerine geçer."""
        self._run("INSERT OR REPLACE INTO saved VALUES (?, ?, ?)", (kind, name, json.dumps(data, ensure_ascii=False)))

    def forget(self, kind: str, name: str) -> None:
        self._run("DELETE FROM saved WHERE kind = ? AND name = ?", (kind, name))

    def decks(self) -> list[dict]:
        rows = self._all(
            """SELECT d.id, d.name, COUNT(c.id) AS total, COALESCE(SUM(c.due <= ?), 0) AS due
               FROM decks d LEFT JOIN cards c ON c.deck_id = d.id GROUP BY d.id ORDER BY d.id DESC""",
            (time.time(),),
        )
        return [dict(r) for r in rows]

    def cards_due(self) -> int:
        return self._all("SELECT COUNT(*) FROM cards WHERE due <= ?", (time.time(),))[0][0]

    def due_cards(self) -> list[dict]:
        """Bütün destelerden bugün tekrar edilecek kartlar."""
        rows = self._all("SELECT * FROM cards WHERE due <= ? ORDER BY id", (time.time(),))
        return [{**dict(r), "source": json.loads(r["source"])} for r in rows]

    def deck(self, deck_id: int) -> dict:
        rows = self._all("SELECT id, name, docs FROM decks WHERE id = ?", (deck_id,))
        if not rows:
            raise KeyError(deck_id)
        cards = [dict(r) for r in self._all("SELECT * FROM cards WHERE deck_id = ? ORDER BY id", (deck_id,))]
        for c in cards:
            c["source"] = json.loads(c["source"])
        due = sum(c["due"] <= time.time() for c in cards)
        return {**dict(rows[0]), "docs": json.loads(rows[0]["docs"]), "due": due, "cards": cards}

    def add_deck(self, name: str, docs: list[str]) -> int:
        return self._run(
            "INSERT INTO decks (name, docs) VALUES (?, ?)", (name, json.dumps(docs, ensure_ascii=False))
        ).lastrowid

    def rename_deck(self, deck_id: int, name: str) -> None:
        self._run("UPDATE decks SET name = ? WHERE id = ?", (name, deck_id))

    def delete_deck(self, deck_id: int) -> None:
        self._run("DELETE FROM decks WHERE id = ?", (deck_id,))

    def add_card(self, deck_id: int, question: str, answer: str, source: dict) -> None:
        self._run(
            "INSERT INTO cards (deck_id, question, answer, source) VALUES (?, ?, ?, ?)",
            (deck_id, question, answer, json.dumps(source, ensure_ascii=False)),
        )

    def import_deck(self, name: str, cards: list[tuple[str, str]]) -> int:
        with self.lock, self.conn:
            deck_id = self.conn.execute("INSERT INTO decks (name, docs) VALUES (?, '[]')", (name,)).lastrowid
            self.conn.executemany(
                "INSERT INTO cards (deck_id, question, answer, source) VALUES (?, ?, ?, '{}')",
                [(deck_id, *card) for card in cards],
            )
        return deck_id

    def edit_card(self, card_id: int, question: str, answer: str) -> None:
        self._run("UPDATE cards SET question = ?, answer = ? WHERE id = ?", (question, answer, card_id))

    def delete_card(self, card_id: int) -> None:
        self._run("DELETE FROM cards WHERE id = ?", (card_id,))

    def grade(self, card_id: int, known: bool) -> None:
        """Bilinen kart giderek uzayan aralıklarla sorulur; bilinmeyen başa döner ve hemen sorulabilir."""
        rows = self._all("SELECT box, due FROM cards WHERE id = ?", (card_id,))
        if not rows:
            raise KeyError(card_id)
        box, due, now = rows[0]["box"], rows[0]["due"], time.time()
        if not known:
            box, due = 0, 0
        elif due <= now:  # zamanından önce çalışılan kartın aralığı değişmez
            box = min(box + 1, len(INTERVALS))
            due = now + INTERVALS[box - 1] * 86400 - 3600 * 4  # ertesi gün biraz erken çalışılırsa da gelsin
        self._run("UPDATE cards SET box = ?, due = ? WHERE id = ?", (box, due, card_id))
        self._run(
            """INSERT INTO reviews VALUES (?, ?, ?)
               ON CONFLICT(day) DO UPDATE SET known = known + excluded.known, missed = missed + excluded.missed""",
            (date.today().isoformat(), int(known), int(not known)),
        )

    def studied(self) -> dict:
        """Bugün ve son 7 günde verilen cevaplar; days, bugün ya da dün biten kesintisiz çalışma günleri."""
        days = {date.fromisoformat(r["day"]): r for r in self._all("SELECT * FROM reviews")}
        today = date.today()
        week = [days[d] for d in (today - timedelta(n) for n in range(7)) if d in days]
        last, streak = today if today in days else today - timedelta(1), 0
        while last - timedelta(streak) in days:
            streak += 1
        now = days.get(today, {"known": 0, "missed": 0})
        return {
            "known": now["known"],
            "missed": now["missed"],
            "week": sum(r["known"] + r["missed"] for r in week),
            "days": streak,
        }

    def note(self, key: str) -> str:
        rows = self._all("SELECT text FROM notes WHERE key = ?", (key,))
        return rows[0]["text"] if rows else ""

    def add_note(self, key: str, text: str) -> None:
        self._run("INSERT OR REPLACE INTO notes (key, text) VALUES (?, ?)", (key, text))
        self._run("DELETE FROM notes WHERE id <= (SELECT MAX(id) FROM notes) - ?", (MAX_NOTES,))

    def messages(self, chat_id: int) -> list[dict]:
        rows = self._all("SELECT id, role, content, data FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,))
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def add(self, chat_id: int, role: str, content: str, data: dict | None = None) -> int:
        self._run("UPDATE chats SET updated = ? WHERE id = ?", (time.time(), chat_id))
        return self._run(
            "INSERT INTO messages (chat_id, role, content, data) VALUES (?, ?, ?, ?)",
            (chat_id, role, content, json.dumps(data or {}, ensure_ascii=False)),
        ).lastrowid

    def last_question(self, chat_id: int) -> str:
        rows = self.messages(chat_id)
        return next((m["content"] for m in reversed(rows) if m["role"] == "user"), "")

    def drop_last_answer(self, chat_id: int) -> None:
        """Yeniden üretmek ya da soruyu düzeltmek için son soruyu ve cevabını siler."""
        self._run(
            "DELETE FROM messages WHERE chat_id = ? AND id >= "
            "(SELECT MAX(id) FROM messages WHERE chat_id = ? AND role = 'user')",
            (chat_id, chat_id),
        )

    def history(self, chat_id: int) -> tuple[list[list[dict]], list[dict]]:
        """Önceki turların model mesajları ve sohbetin kaynakları."""
        turns, sources = [], {}
        for m in self.messages(chat_id):
            if m["role"] == "assistant":
                turns.append(m["data"].get("trace") or [])
                sources.update({s["n"]: s for s in m["data"].get("sources", [])})
        return [t for t in turns if t], list(sources.values())
