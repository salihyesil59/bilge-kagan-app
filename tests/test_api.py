from __future__ import annotations

import ctypes
import json
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import fake_llama
import pypdfium2
import pypdfium2.raw as raw
import pytest
from starlette.testclient import TestClient

from bilge_kagan import api, hardware, library, llama, ocr, pdfpage, runtime, webtools
from bilge_kagan import engine as engine_module
from bilge_kagan.engine import Engine
from bilge_kagan.library import LibraryService
from bilge_kagan.store import Store, anki, read_cards

TEXT = "Entropi bir sistemin düzensizliğinin ölçüsüdür. Yalıtılmış sistemde entropi azalmaz."


def wait(condition, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("beklenen durum oluşmadı")


@pytest.fixture
def engine(home, tmp_path, monkeypatch):
    fake_llama.install(monkeypatch.setattr)
    fake_llama.prepare(home, tmp_path / "library")
    (tmp_path / "library" / "fizik.md").write_text(TEXT, encoding="utf-8")
    e = Engine()
    e.start()
    yield e
    e.close()
    if e.library.lib:
        e.library._thread.join(5)
        e.library.lib.conn.close()


@pytest.fixture
def client(engine):
    c = TestClient(api.create(engine, "anahtar"), base_url="http://127.0.0.1")
    assert c.get("/?token=anahtar").status_code == 200
    wait(lambda: engine.chat.state == "ready" and engine.library.status()["embedded"] == 1)
    return c


def ask(client, **body):
    r = client.post("/api/ask", json=body)
    return [json.loads(line) for line in r.text.splitlines()]


def test_requests_without_the_session_are_refused(engine):
    app = api.create(engine, "anahtar")
    assert TestClient(app, base_url="http://127.0.0.1").get("/api/state").status_code == 403
    assert TestClient(app, base_url="http://127.0.0.1").get("/?token=yanlis").status_code == 403
    good = TestClient(app, base_url="http://127.0.0.1", cookies={api.COOKIE: "anahtar"})
    assert good.get("/api/state").status_code == 200
    assert good.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    assert good.post("/api/stop", headers={"origin": "http://evil.example"}).status_code == 403


def test_question_is_answered_from_the_library(client, engine):
    events = ask(client, text="Entropi sistemin düzensizliğinin ölçüsüdür")
    chat_id = events[0]["id"]
    result = next(e for e in events if e["type"] == "tool_result")
    assert result["sources"][0]["path"] == "fizik.md"
    assert events[-1]["type"] == "done"
    messages = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["data"]["steps"][0]["name"] == "search_library" and "trace" not in messages[1]["data"]
    assert TEXT in client.get(f"/api/passage/{result['sources'][0]['chunk']}").json()["text"]

    ask(client, chat=chat_id, again=True)
    assert len(client.get(f"/api/chats/{chat_id}").json()["messages"]) == 2
    client.patch(f"/api/chats/{chat_id}", json={"title": "Yeni ad"})
    assert client.get("/api/chats").json()["chats"][0]["title"] == "Yeni ad"
    client.delete(f"/api/chats/{chat_id}")
    assert client.get("/api/chats").json()["chats"] == []


def test_nearly_empty_chunks_are_not_found(client, engine, monkeypatch):
    rows = [{"id": i, "title": "t", "path": "a.md", "locator": None, "text": t, "score": 0.9}
            for i, t in enumerate(["ii", "12 | 2026-01-01", TEXT, TEXT])]  # fmt: skip
    monkeypatch.setattr(engine.library.lib, "search", lambda query, k, sources: rows)
    assert [h["id"] for h in engine.library.search("x", 1)] == [2]


def test_plain_chat_stays_plain(client, engine, monkeypatch):
    bodies, post = [], engine.chat.post
    monkeypatch.setattr(
        engine.chat, "post", lambda path, body, *a, **k: (bodies.append(body), post(path, body, *a, **k))[1]
    )
    question = "Entropi sistemin düzensizliğinin ölçüsüdür"
    events = ask(client, text=question, plain=True)
    chat_id = events[0]["id"]
    assert events[-1]["type"] == "done" and not [e for e in events if e["type"] == "tool"]
    ask(client, chat=chat_id, text=question)
    ask(client, chat=chat_id, again=True)
    sent = [b for b in bodies if "messages" in b]
    assert len(sent) == 3
    assert all("tools" not in b and {m["role"] for m in b["messages"]} <= {"user", "assistant"} for b in sent)
    assert client.get(f"/api/chats/{chat_id}").json()["plain"] is True
    assert client.get("/api/chats").json()["chats"][0]["plain"] == 1


def test_error_while_answering_is_kept_in_the_chat(client, engine, monkeypatch):
    def broken(*args, **kwargs):
        raise ConnectionError

    monkeypatch.setattr(engine.chat, "post", broken)
    events = ask(client, text="selam")
    assert events[-1]["type"] == "error" and "bağlantı kesildi" in events[-1]["text"]
    assert not engine._answering.locked() and not engine.library.hold.is_set()


def test_settings(client, engine):
    assert client.post("/api/settings", json={"ctx": 1}).status_code == 400
    assert client.post("/api/preview", json={"ctx": 16384}).json()["ctx"] == 16384
    assert engine.settings["ctx"] == "auto"
    before = engine.chat.port
    client.post("/api/settings", json={"temperature": 0.5})
    time.sleep(0.3)
    assert engine.chat.port == before  # örnekleme ayarı modeli yeniden açmaz
    client.post("/api/settings", json={"ctx": 16384})
    wait(lambda: engine.chat.state == "ready" and engine.ctx == 16384)
    assert engine.chat.port != before


def test_model_in_use_cannot_be_deleted(client, engine):
    used = engine.config()["chat_model"]
    assert client.post(f"/api/models/{used}/delete").status_code == 400
    assert client.post("/api/models/yok/delete").status_code == 404


def test_upload(client, engine, tmp_path):
    folder = tmp_path / "library"
    assert client.post("/api/library/upload?name=a.exe", content=b"x").status_code == 400
    names = [client.post("/api/library/upload?name=../../not.txt", content=b"kuantum").json()["path"] for _ in range(2)]
    assert names == ["not.txt", "not (2).txt"]
    assert sorted(p.name for p in folder.glob("*.*") if p.is_file()) == ["fizik.md", "not (2).txt", "not.txt"]
    wait(lambda: engine.library.status()["files"] == 3)


def test_missing_server_file_is_reported(engine, home):
    wait(lambda: engine.chat.state == "ready")
    engine.runtime.command()[0].unlink()
    engine.close_servers()
    engine.start()
    wait(lambda: engine.chat.state == "error")
    assert "dosyaları eksik" in engine.chat.error
    assert engine.state()["runtime"]["active"]["ok"] is False


def test_library_takes_over_an_index_without_vectors(tmp_path, monkeypatch):
    """local-library komut satırının oluşturduğu indeks ("default" modeli, vektör yok) anlamsal aramaya hazırlanır."""
    fake_llama.install(monkeypatch.setattr)
    folder = tmp_path / "library"
    (folder / "a.txt").write_text(TEXT, encoding="utf-8")
    (folder / "bozuk.pdf").write_bytes(b"pdf degil")
    service = LibraryService(folder)
    service.start()
    wait(lambda: service.status()["files"] == 1 and service.status()["failed"] == ["bozuk.pdf"])
    db = folder / ".local-library" / "library.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('embedding_model', 'default')")
    conn.close()
    assert service.search("entropi sistem", 3)[0]["score"] is None
    server = llama.Server("embed")
    server.start(None, {}, [])
    service.connect(server.url, server.key, "Kagan-Bilge-embedding-1B")
    wait(lambda: service.status()["embedded"] == 1)
    hit = service.search(TEXT, 3)[0]
    assert hit["score"] > 0.9 and hit["path"] == "a.txt"
    service.close()
    service._thread.join(5)
    service.lib.conn.close()
    server.stop()


def test_keyword_relevance_without_vectors():
    h = {"score": None, "text": "Yalıtılmış sistemin entropisi azalmaz."}
    assert LibraryService.relevant("entropinin sistemdeki yeri nedir", {**h, "text": h["text"] + " yeri"}, 0.4)
    assert not LibraryService.relevant("selam", h, 0.4)
    assert not LibraryService.relevant("İstanbul'da bugün hava nasıl", h, 0.4)


def test_web_results_are_parsed(monkeypatch):
    blocks = "1. Başlık\n   https://a.example/x\n   özet bir\n\n2. İki\n   https://b.example/\n   "
    monkeypatch.setattr(webtools.web, "search", lambda q, n: blocks)
    assert webtools.search("x", 5) == [
        {"title": "Başlık", "url": "https://a.example/x", "text": "özet bir"},
        {"title": "İki", "url": "https://b.example/", "text": ""},
    ]


def test_large_library_is_embedded_on_the_gpu_while_the_chat_is_idle(home, tmp_path, monkeypatch):
    for name, value in {"BULK_MIN": 5, "BULK_IDLE": 0, "BULK_CHECK": 0.05}.items():
        monkeypatch.setattr(engine_module, name, value)
    gpu = hardware.Hardware("x", 8, 32000, [hardware.Gpu("y", "amd", 8188)])
    monkeypatch.setattr(hardware, "detect", lambda: gpu)
    used, embed_args = [], llama.embed_args
    monkeypatch.setattr(llama, "embed_args", lambda m, cfg: used.append(cfg["embed_device"]) or embed_args(m, cfg))
    fake_llama.install(monkeypatch.setattr, delay=0.2)
    fake_llama.prepare(home, tmp_path / "library")
    for i in range(200):
        (tmp_path / "library" / f"{i}.md").write_text(f"{TEXT} {i}", encoding="utf-8")
    e = Engine()
    e.settings.update({"backend": "vulkan"})
    assert e.config()["embed_bulk"]
    e.start()
    wait(lambda: e.chat.state == "resting")
    chat = e.store.create("selam")
    assert list(e.answer(chat, "selam"))[-1]["type"] == "done"  # soru gelince sohbet modeli geri açılır
    wait(lambda: e.library.status()["embedded"] == 200 and e.chat.state == "ready", 60)
    assert "gpu" in used and used[-1] == "cpu"
    e.close()
    e.library._thread.join(5)
    e.library.lib.conn.close()


def test_server_killed_from_outside_is_noticed(home):
    """Dışarıdan sonlandırılan sunucu "hazır" görünmeye devam etmemeli."""
    server = llama.Server("embed")
    server.proc = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    server.state = "ready"
    assert not server.crashed()
    server.proc.kill()
    server.proc.wait(10)
    assert server.crashed() and server.state == "error" and "kapandı" in server.error
    server.stop()
    assert server.state == "stopped" and not server.crashed()


def test_downloaded_files_are_shown_in_explorer(client, engine, monkeypatch):
    opened = []
    monkeypatch.setattr(api.subprocess, "Popen", opened.append)
    monkeypatch.setattr(api.os, "startfile", lambda path: opened.append(str(path)))
    model = next(m for m in engine.models.all() if m["installed"])
    assert client.post("/api/show", json={"model": model["id"]}).status_code == 200
    assert opened.pop() == f'explorer.exe /select,"{model["path"]}"'
    missing = next(m for m in engine.models.all() if not m["installed"])
    assert client.post("/api/show", json={"model": missing["id"]}).status_code == 400
    assert client.post("/api/show", json={}).status_code == 200
    assert opened.pop().startswith(client.get("/api/state").json()["runtime_dir"])


def test_runtime_update_does_not_load_the_model(client, engine, monkeypatch):
    """Yüklü olmayan model güncellemeyle yüklenmez; yüklü olan yeni sürümle bir kez yeniden açılır."""
    starts, start, runs = [], llama.Server.start, []
    monkeypatch.setattr(
        llama.Server, "start", lambda self, exe, *a: starts.append((self.name, exe.parent.name)) or start(self, exe, *a)
    )
    monkeypatch.setattr(engine_module.subprocess, "run", lambda command, **k: runs.append(command[1:]))

    def update(tag):
        monkeypatch.setattr(runtime, "latest_release", lambda: {"tag": tag})
        folder = engine.runtime.root / f"{tag}-cpu"
        folder.mkdir()
        (folder / "llama-server.exe").write_bytes(b"")
        monkeypatch.setattr(engine.runtime, "_missing", lambda release, backend: ([], folder, ""))
        assert client.post("/api/runtime/update", json={}).status_code == 200
        wait(lambda: engine.settings["runtime"] == folder.name)
        wait(lambda: not any(t.name in ("runtime-finish", "load") for t in threading.enumerate()))

    engine.eject()
    update("b2")
    assert runs == [["--version"]] and not starts and engine.chat.state == "stopped"
    engine.start()
    wait(lambda: engine.chat.state == "ready")
    starts.clear()
    update("b3")
    assert sorted(starts) == [("chat", "b3-cpu"), ("embed", "b3-cpu")] and engine.chat.state == "ready"


def test_model_chosen_during_setup_becomes_the_one_to_use(home, tmp_path, monkeypatch):
    fake_llama.install(monkeypatch.setattr)
    fake_llama.prepare(home, tmp_path / "library", setup_done=False)
    e = Engine()
    path = tmp_path / "benim.gguf"
    path.write_bytes(b"GGUF1234")
    dialogs = api.Dialogs()
    dialogs.file = lambda types, many: [str(path)]
    c = TestClient(api.create(e, "anahtar", dialogs), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    assert c.post("/api/models/add", json={"kind": "embed"}).status_code == 400
    assert c.post("/api/models/add", json={"kind": "chat"}).status_code == 200
    state = c.get("/api/state").json()
    assert state["config"]["chat_model"].startswith("yerel-") and state["config"]["embed_model"]
    assert c.post("/api/settings", json={"chat_model": "auto"}).status_code == 200
    assert not c.get("/api/state").json()["config"]["chat_model"].startswith("yerel-")
    e.close()


def test_models_are_loaded_and_ejected_by_the_user(home, tmp_path, monkeypatch):
    fake_llama.install(monkeypatch.setattr)
    fake_llama.prepare(home, tmp_path / "library")
    (tmp_path / "library" / "fizik.md").write_text(TEXT, encoding="utf-8")
    e = Engine()
    c = TestClient(api.create(e, "anahtar"), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    e.load()  # uygulama açılışı: belgeler okunur, model yüklenmez
    wait(lambda: e.library.status()["files"] == 1)
    c.post("/api/settings", json={"ctx": 16384})
    e._load()
    assert e.chat.state == e.embed.state == "stopped"
    assert "yüklü değil" in ask(c, text="selam")[-1]["text"]

    c.post("/api/load")
    wait(lambda: e.chat.state == e.embed.state == "ready")
    assert ask(c, text="selam")[-1]["type"] == "done"
    c.post("/api/eject")
    assert e.chat.state == e.embed.state == "stopped" and not e.chat.alive()
    e._load()
    assert e.chat.state == "stopped"  # ayar değişikliği çıkarılan modeli geri açmaz
    e.close()
    e.library._thread.join(5)
    e.library.lib.conn.close()


def test_loaded_model_is_updated_and_reopened(client, engine, monkeypatch):
    wait(lambda: engine.chat.state == "ready")
    model_id = engine.config()["chat_model"]
    m = engine.models.get(model_id)

    def fetch(url, dest, *rest):
        assert engine.chat.state == "ready"  # indirme sürerken sohbet edilebilir
        dest.write_bytes(b"yeni")
        return dest

    starts, start = [], llama.Server.start
    monkeypatch.setattr(llama.Server, "start", lambda self, *a: starts.append(self.name) or start(self, *a))
    monkeypatch.setattr("bilge_kagan.models.fetch", fetch)
    monkeypatch.setattr(
        "bilge_kagan.models.published", lambda page: {m["file"]: {"size": 4, "sha256": "f" * 64, "url": "yeni"}}
    )
    assert client.post("/api/models/check").json() == {"updates": 1}
    assert client.post(f"/api/models/{model_id}/update").status_code == 200
    wait(lambda: "chat" in starts and engine.chat.state == "ready")
    assert Path(m["path"]).read_bytes() == b"yeni" and not engine.models.outdated()
    assert client.post(f"/api/models/{model_id}/update").status_code == 400


def test_eject_cancels_loading(engine, monkeypatch):
    wait(lambda: engine.chat.state == "ready")
    engine.eject()
    opened, go, stop = [], threading.Event(), llama.Server.stop

    def slow(self, exe, env, args):
        opened.append(self.name)
        go.wait(10)
        raise llama.ServerError("kapatıldı")

    monkeypatch.setattr(llama.Server, "start", slow)
    monkeypatch.setattr(llama.Server, "stop", lambda self: (go.set(), stop(self)))
    engine.start()
    assert engine.chat.state == "starting"
    wait(lambda: opened)
    engine.eject()
    assert opened == ["embed"] and engine.chat.state == engine.embed.state == "stopped"


def test_question_is_edited(client, engine):
    chat_id = ask(client, text="Entropi nedir")[0]["id"]
    ask(client, chat=chat_id, text="Enerji nedir", again=True)
    messages = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert [m["content"] for m in messages if m["role"] == "user"] == ["Enerji nedir"] and len(messages) == 2


def test_question_is_kept_when_the_model_is_not_ready(client, engine):
    chat_id = ask(client, text="Entropi nedir")[0]["id"]
    engine.eject()
    assert ask(client, chat=chat_id, again=True)[-1]["type"] == "busy"
    assert len(client.get(f"/api/chats/{chat_id}").json()["messages"]) == 2


def test_chat_limited_to_a_document(client, engine, tmp_path):
    other = tmp_path / "library" / "tarih.md"
    other.write_text("Entropi sözcüğünü Clausius 1865 yılında kullandı.", encoding="utf-8")
    engine.library.wake()
    wait(lambda: engine.library.status()["embedded"] == 2)
    files = client.get("/api/library/files").json()["files"]
    assert [f["path"] for f in files] == ["fizik.md", "tarih.md"] and all(f["chunks"] == 1 for f in files)

    def sources(events):
        return {s["path"] for e in events if e["type"] == "tool_result" for s in e["sources"]}

    events = ask(client, text="Entropi nedir", docs=["tarih.md"])
    chat_id = events[0]["id"]
    assert sources(events) == {"tarih.md"}
    assert client.get(f"/api/chats/{chat_id}").json()["docs"] == ["tarih.md"]
    client.patch(f"/api/chats/{chat_id}", json={"docs": ["fizik.md"]})
    assert sources(ask(client, chat=chat_id, text="Entropi nedir")) == {"fizik.md"}
    summary = ask(client, chat=chat_id, text="Bu belgeyi özetle")
    assert next(e for e in summary if e["type"] == "tool")["name"] == "summarize" and summary[-1]["type"] == "done"

    ask(client, text="Özetle", docs=["tarih.md"])
    assert client.get("/api/chats?q=ozet: tar").json()["chats"][0]["title"] == "Özet: tarih"

    client.patch(f"/api/chats/{chat_id}", json={"docs": ["../gizli.md"]})
    assert "bulunamadı" in ask(client, chat=chat_id, text="Entropi nedir")[-1]["text"]
    assert client.post("/api/open", json={"doc": "../gizli.md"}).status_code == 400


def test_new_file_types_are_kept_apart_from_local_library(client, engine, tmp_path):
    page = tmp_path / "library" / "sayfa.html"
    page.write_text("<p>Kuantum dolanıklığı uzak parçacıkları bağlar.</p>", encoding="utf-8")
    engine.library.wake()
    wait(lambda: engine.library.status()["files"] == 2)
    assert engine.library.search("Kuantum dolanıklığı", 3)[0]["path"] == "sayfa.html"
    with engine.library.lock:
        rows = engine.library.lib.conn.execute("SELECT kind FROM docs ORDER BY path").fetchall()
    assert [r["kind"] for r in rows] == ["text", "office"]
    page.unlink()
    engine.library.wake()
    wait(lambda: engine.library.status()["files"] == 1)


def test_chat_is_exported(engine, tmp_path):
    dialogs, asked = api.Dialogs(), []
    out = tmp_path / "sohbet.md"
    dialogs.save = lambda name: asked.append(name) or str(out)
    c = TestClient(api.create(engine, "anahtar", dialogs), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    chat_id = engine.store.create("Isı/iş nedir?")
    engine.store.add(chat_id, "user", "Isı nedir?")
    source = {"n": 1, "type": "library", "title": "Fizik", "path": "f.pdf", "page": 3}
    unused = {"n": 2, "type": "web", "title": "Web", "url": "https://a.example"}
    engine.store.add(chat_id, "assistant", "Enerji [1].", {"sources": [source, unused]})
    assert c.post(f"/api/chats/{chat_id}/export").json()["saved"] == str(out)
    text = out.read_text(encoding="utf-8")
    assert "## Soru\n\nIsı nedir?" in text and "- [1] Fizik (f.pdf, s. 3)" in text and "a.example" not in text
    assert asked == ["Isı iş nedir.md"]
    dialogs.save = lambda name: ""
    assert c.post(f"/api/chats/{chat_id}/export").json()["saved"] == ""
    assert c.post("/api/chats/999/export").status_code == 404


def pdf(path, text="", pages=1):
    """Metinli PDF; metin verilmezse taranmış belge gibi boş sayfalar."""
    doc = pypdfium2.PdfDocument.new()
    for _ in range(pages):
        page = doc.new_page(595, 842)
        if text:
            font = raw.FPDFText_LoadStandardFont(doc, b"Helvetica")
            obj = raw.FPDFPageObj_CreateTextObj(doc, font, 20)
            data = (text + "\0").encode("utf-16-le")
            raw.FPDFText_SetText(obj, ctypes.cast(data, raw.FPDF_WIDESTRING))
            raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, 50, 700)
            raw.FPDFPage_InsertObject(page, obj)
            page.gen_content()
    doc.save(path)
    doc.close()


def test_scanned_pdf_is_recognized_once(client, engine, tmp_path, monkeypatch):
    read = []
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(
        ocr, "read_page", lambda path, n: read.append(n) or f"Kervansaray yolcuları ağırlardı, sayfa {n}."
    )
    client.post("/api/settings", json={"ocr": "off"})
    pdf(tmp_path / "library" / "tarama.pdf", pages=2)
    engine.library.wake()
    wait(lambda: client.get("/api/state").json()["library"]["textless"] == ["tarama.pdf"])
    assert not read
    client.post("/api/settings", json={"ocr": "on"})
    wait(lambda: not client.get("/api/state").json()["library"]["textless"])
    assert {h["path"] for h in engine.library.search("kervansaray", 2)} == {"tarama.pdf"}

    lib = engine.library.lib  # indeks yeniden kurulmuş gibi: sayfalar yeniden tanınmaz
    with engine.library.lock:
        doc = lib.conn.execute("SELECT id FROM docs WHERE path LIKE '%tarama.pdf'").fetchone()["id"]
        lib._delete_chunks(doc)
        lib.conn.execute("DELETE FROM docs WHERE id = ?", (doc,))
        lib.conn.commit()
        engine.library._signature = None
    engine.library.wake()
    wait(lambda: any(d["path"] == "tarama.pdf" and d["chunks"] for d in engine.library.documents()))
    assert read == [1, 2]


@pytest.mark.skipif(not ocr.available(), reason="Windows OCR yok")
def test_windows_recognizes_text(tmp_path):
    pdf(tmp_path / "a.pdf", "Kervansaray 1453")
    assert "Kervansaray 1453" in ocr.read_page(tmp_path / "a.pdf", 1)


def test_source_is_shown_on_its_pdf_page(client, engine, tmp_path):
    pdf(tmp_path / "library" / "kervan.pdf", "Kervansaray yolculara barinak saglardi.", pages=2)
    engine.library.wake()
    wait(lambda: any(h["path"] == "kervan.pdf" for h in engine.library.search("kervansaray", 3)))
    chunk = next(h["id"] for h in engine.library.search("kervansaray", 3) if h["path"] == "kervan.pdf")
    assert client.get(f"/api/passage/{chunk}").json()["pages"] == 2
    plain = client.get(f"/api/passage/{chunk}/1")
    marked = client.get(f"/api/passage/{chunk}/1", params={"q": "Kervansaray yolculara barinak olurdu"})
    assert plain.headers["content-type"] == "image/png" and plain.content.startswith(b"\x89PNG")
    assert marked.status_code == 200 and marked.content != plain.content
    assert client.get(f"/api/passage/{chunk}/9").status_code == 400


def test_marked_sentence():
    text = "İlk cümle başka. Köylüler topraklarını tefecilere kaptırdı. Son cümle."
    start, length = pdfpage.find(text, "Köylülerin toprakları tefecilere geçti")
    assert text[start : start + length] == "Köylüler topraklarını tefecilere kaptırdı."
    assert pdfpage.find(text, "Bambaşka bir konu") is None


def test_pinned_chats_come_first(client):
    for text in ("birinci", "ikinci"):
        ask(client, text=text)
    second, first = client.get("/api/chats").json()["chats"]
    client.patch(f"/api/chats/{first['id']}", json={"pinned": True})
    assert [c["id"] for c in client.get("/api/chats").json()["chats"]] == [first["id"], second["id"]]


def test_collections_and_prompts_are_saved(client):
    client.post("/api/saved/collection", json={"name": " Tez ", "docs": ["a.pdf"]})
    items = client.post("/api/saved/collection", json={"name": "Tez", "docs": ["a.pdf", "b.pdf"]}).json()["items"]
    assert items == [{"name": "Tez", "data": ["a.pdf", "b.pdf"]}]
    assert client.post("/api/saved/collection", json={"name": "Boş", "docs": []}).status_code == 400
    assert client.post("/api/saved/baska", json={"name": "x", "text": "y"}).status_code == 400
    client.post("/api/saved/prompt", json={"name": "Kısa", "text": "Kısaca anlat:"})
    assert client.get("/api/saved/prompt").json()["items"] == [{"name": "Kısa", "data": "Kısaca anlat:"}]
    assert client.request("DELETE", "/api/saved/prompt", json={"name": "Kısa"}).json()["items"] == []


def make_cards(client, **body):
    r = client.post("/api/decks/make", json={"count": 10, **body})
    return [json.loads(line) for line in r.text.splitlines()]


def test_cards_are_made_studied_and_exported(engine, tmp_path):
    dialogs = api.Dialogs()
    dialogs.save = lambda name: str(tmp_path / name)
    c = TestClient(api.create(engine, "anahtar", dialogs), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    c.post("/api/eject", json={})
    assert make_cards(c, docs=["fizik.md"]) == [{"type": "error", "text": "Model yüklü değil. Önce modeli yükleyin."}]
    c.post("/api/load", json={})
    wait(lambda: engine.chat.state == "ready" and engine.library.status()["embedded"] == 1)

    events = make_cards(c, docs=["fizik.md"])
    deck_id = events[-1]["id"]
    assert events[-1] == {"type": "deck", "id": deck_id, "made": 2}
    deck = c.get(f"/api/decks/{deck_id}").json()
    assert deck["name"] == "fizik" and deck["due"] == 2 and deck["cards"][0]["source"]["path"] == "fizik.md"
    assert make_cards(c, deck=deck_id)[-2]["type"] == "error"  # aynı sorular yeniden eklenmez

    card = deck["cards"][0]["id"]
    c.patch(f"/api/cards/{card}", json={"known": True})
    assert c.get("/api/decks").json()["decks"][0]["due"] == 1
    c.patch(f"/api/cards/{card}", json={"known": False})
    c.patch(f"/api/cards/{card}", json={"question": "Entropi\tnedir?", "answer": 'Bir "ölçü"'})
    assert c.patch(f"/api/cards/{card}", json={"question": " ", "answer": "x"}).status_code == 400
    c.post(f"/api/decks/{deck_id}/export", json={})
    lines = (tmp_path / "fizik.txt").read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#separator:tab" and lines[2] == '"Entropi\tnedir?"\t"Bir ""ölçü"""'
    c.delete(f"/api/decks/{deck_id}")
    assert c.get("/api/decks").json()["decks"] == [] and c.get(f"/api/decks/{deck_id}").status_code == 404


def test_known_cards_are_asked_less_often(monkeypatch):
    store, now = Store(), [1_000_000.0]
    monkeypatch.setattr("bilge_kagan.store.time.time", lambda: now[0])
    deck = store.add_deck("Deste", ["a.md"])
    store.add_card(deck, "S", "C", {})
    card = store.deck(deck)["cards"][0]["id"]
    gaps = []
    for _ in range(3):
        store.grade(card, True)
        due = store.deck(deck)["cards"][0]["due"]
        store.grade(card, True)  # zamanından önce: değişmez
        assert store.deck(deck)["cards"][0]["due"] == due
        gaps.append(round((due - now[0]) / 86400))
        now[0] = due
    assert gaps == [1, 3, 7]
    store.grade(card, False)
    assert store.deck(deck)["cards"][0]["box"] == 0 and store.deck(deck)["due"] == 1


def test_card_is_added_by_hand_and_from_a_chat(client, engine):
    source = {"n": 1, "type": "library", "title": "fizik", "path": "fizik.md", "page": None, "chunk": 1, "text": "uzun"}
    body = {"name": "Sohbetten", "question": "Entropi nedir?", "answer": "Düzensizliğin ölçüsü.", "source": source}
    deck = client.post("/api/cards", json=body).json()["deck"]
    assert client.post("/api/cards", json={"deck": deck, "question": "S", "answer": "C"}).json() == {"deck": deck}
    found = client.get(f"/api/decks/{deck}").json()
    assert found["name"] == "Sohbetten" and [c["question"] for c in found["cards"]] == ["Entropi nedir?", "S"]
    assert found["cards"][0]["source"]["chunk"] == 1 and "text" not in found["cards"][0]["source"]
    assert client.get("/api/state").json()["cards_due"] == 2
    client.patch(f"/api/cards/{found['cards'][0]['id']}", json={"known": True})
    assert client.get("/api/state").json()["cards_due"] == 1
    assert client.post("/api/cards", json={"deck": deck, "question": " ", "answer": "C"}).status_code == 400
    assert client.post("/api/cards", json={"deck": 999, "question": "S", "answer": "C"}).status_code == 404
    made = client.post("/api/decks/make", json={"deck": deck, "count": 5}).text
    assert "Önce belge seçin" in made  # belgesi olmayan deste


def test_backup_is_restored(engine, home, tmp_path):
    dialogs, path = api.Dialogs(), tmp_path / "yedek.sqlite"
    dialogs.save = lambda name: str(path)
    dialogs.file = lambda types, many: [str(path)]
    c = TestClient(api.create(engine, "anahtar", dialogs), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    kept = engine.store.create("Yedekteki sohbet")
    engine.store.add(kept, "user", "İlk soru")
    assert c.post("/api/backup", json={}).json() == {"saved": str(path)}
    assert [p.name for p in tmp_path.glob("yedek*")] == ["yedek.sqlite"]
    engine.store.delete(kept)
    engine.store.create("Sonraki sohbet")
    assert c.post("/api/restore", json={}).json() == {"restored": True}
    assert [x["title"] for x in engine.store.search("ilk")] == ["Yedekteki sohbet"]
    engine.store.create("Yazılabiliyor")
    before = Store(home / "chats-onceki.sqlite")
    assert [x["title"] for x in before.chats()] == ["Sonraki sohbet"]
    before.conn.close()
    engine.store.restore(home / "chats-onceki.sqlite", home / "chats-onceki.sqlite")  # geri yüklemeden vazgeçme
    assert [x["title"] for x in engine.store.chats()] == ["Sonraki sohbet"]
    engine.store.restore(home / "chats-onceki.sqlite", home / "chats-onceki.sqlite")

    path.write_bytes(b"yedek degil" * 500)
    assert c.post("/api/restore", json={}).status_code == 400
    assert len(engine.store.chats()) == 2
    with engine._answering:
        assert c.post("/api/restore", json={}).status_code == 400


def test_backup_of_an_old_version_is_upgraded(tmp_path):
    old = sqlite3.connect(tmp_path / "eski.sqlite")
    old.executescript(
        """CREATE TABLE chats (id INTEGER PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id INTEGER, role TEXT, content TEXT, data TEXT);
        INSERT INTO chats VALUES (1, 'Eski', 1);"""
    )
    old.close()
    store = Store(tmp_path / "yeni.sqlite")
    store.restore(tmp_path / "eski.sqlite", tmp_path / "onceki.sqlite")
    assert store.chats()[0]["title"] == "Eski" and store.chats()[0]["pinned"] == 0 and store.decks() == []
    store.conn.close()


def test_documents_are_searched_without_a_model(client, engine, tmp_path):
    engine.eject()
    long = "Giriş cümlesi. " * 40 + "Işığın KIRILMASI Snell yasasıyla açıklanır."
    (tmp_path / "library" / "optik.md").write_text(long, encoding="utf-8")
    engine.library.wake()
    wait(lambda: engine.library.status()["files"] == 2)
    found = client.get("/api/library/search", params={"q": "ışığın kırılması nedir"}).json()
    assert [h["path"] for h in found["hits"]] == ["optik.md"] and "kirilm" in found["words"]
    text = found["hits"][0]["text"]
    assert "KIRILMASI" in text and text.startswith("…") and len(text) < 330
    assert client.get(f"/api/passage/{found['hits'][0]['chunk']}").status_code == 200
    assert client.get("/api/library/search", params={"q": "fotosentez"}).json()["hits"] == []
    for q in ("", '"', "%%", "( OR"):
        assert client.get("/api/library/search", params={"q": q}).status_code == 200


def test_due_cards_of_all_decks(client, engine):
    decks = [engine.store.add_deck(name, []) for name in ("A", "B")]
    for d in decks:
        engine.store.add_card(d, f"S{d}", "C", {})
    cards = client.get("/api/cards/due").json()["cards"]
    assert [c["deck_id"] for c in cards] == decks and cards[0]["source"] == {}
    client.patch(f"/api/cards/{cards[0]['id']}", json={"known": True})
    assert [c["deck_id"] for c in client.get("/api/cards/due").json()["cards"]] == decks[1:]


def test_document_is_sent_to_the_recycle_bin(client, engine, tmp_path, monkeypatch):
    gone = []
    monkeypatch.setattr(library, "recycle", lambda path: gone.append(path.name) or path.unlink())
    assert client.post("/api/library/delete", json={"doc": "yok.md"}).status_code == 400
    outside = tmp_path / "disarida.md"
    outside.write_text(TEXT, encoding="utf-8")
    assert client.post("/api/library/delete", json={"doc": "../disarida.md"}).status_code == 400
    assert client.post("/api/library/delete", json={"doc": "fizik.md"}).status_code == 200
    assert gone == ["fizik.md"] and outside.is_file()
    wait(lambda: client.get("/api/library/files").json()["files"] == [])


def test_locked_document_is_not_deleted(tmp_path):
    path = tmp_path / "acik.md"
    path.write_text("x", encoding="utf-8")
    with path.open("rb"), pytest.raises(ValueError, match="silinemedi"):
        library.recycle(path)
    assert path.is_file()


def test_cards_are_imported(engine, tmp_path):
    dialogs, path = api.Dialogs(), tmp_path / "Tarih.txt"
    dialogs.file = lambda types, many: [str(path)]
    c = TestClient(api.create(engine, "anahtar", dialogs), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    path.write_text(anki([{"question": "Ne\nzaman?", "answer": 'O "gün"'}]), encoding="utf-8")
    r = c.post("/api/decks/import", json={}).json()
    deck = c.get(f"/api/decks/{r['deck']}").json()
    assert deck["name"] == "Tarih" and deck["due"] == 1
    assert (deck["cards"][0]["question"], deck["cards"][0]["answer"]) == ("Ne\nzaman?", 'O "gün"')
    path.write_bytes("Şehir;İl\nBafra;Samsun\n".encode("cp1254"))
    r = c.post("/api/decks/import", json={}).json()
    assert r["count"] == 2 and c.get(f"/api/decks/{r['deck']}").json()["cards"][0]["question"] == "Şehir"
    path.write_text("tek sütun\n", encoding="utf-8")
    assert c.post("/api/decks/import", json={}).status_code == 400


def test_anki_columns_and_html():
    text = (
        "#separator:tab\n#html:true\n#guid column:1\n#notetype column:2\n#deck column:3\n#tags column:6\n"
        "x1\tBasic\tDeste\tH<sub>2</sub>O &amp; tuz[sound:a.mp3]\tbir<br>iki\tetiket\n"
        "x2\tBasic\tDeste\t\tboş soru\t\n"
    )
    assert read_cards(text) == [("H2O & tuz", "bir\niki")]
    assert read_cards("a < b,c\n") == [("a < b", "c")]


def test_chat_is_continued_in_a_copy(client, engine):
    chat = ask(client, text="Entropi sistemin düzensizliğinin ölçüsüdür", docs=["fizik.md"])[0]["id"]
    ask(client, chat=chat, text="İkinci soru")
    before = client.get(f"/api/chats/{chat}").json()
    new = client.post(f"/api/chats/{chat}/copy", json={"answers": 1}).json()["id"]
    copy = client.get(f"/api/chats/{new}").json()
    assert [m["content"] for m in copy["messages"]] == [m["content"] for m in before["messages"][:2]]
    assert copy["docs"] == ["fizik.md"] and engine.store.title(new).endswith("(kopya)")
    assert engine.store.history(new)[0]  # model önceki turu görür
    ask(client, chat=new, text="Başka yön")
    assert client.get(f"/api/chats/{chat}").json() == before
    for answers in (0, 9):
        assert client.post(f"/api/chats/{chat}/copy", json={"answers": answers}).status_code == 400
    assert client.post("/api/chats/999/copy", json={"answers": 1}).status_code == 404


def test_studied_days_are_counted(home):
    store = Store()
    assert store.studied() == {"known": 0, "missed": 0, "week": 0, "days": 0}
    today = date.today()
    for back in (1, 2, 4, 9):
        store._run("INSERT INTO reviews VALUES (?, 2, 1)", ((today - timedelta(back)).isoformat(),))
    assert store.studied() == {"known": 0, "missed": 0, "week": 9, "days": 2}  # bugün henüz çalışılmadı
    store.add_card(store.add_deck("D", []), "S", "C", {})
    card = store.due_cards()[0]["id"]
    store.grade(card, False)
    store.grade(card, True)
    assert store.studied() == {"known": 1, "missed": 1, "week": 11, "days": 3}
    store.conn.close()
