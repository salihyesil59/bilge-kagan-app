from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import fake_llama
import pytest
from starlette.testclient import TestClient

from bilge_kagan import api, hardware, llama, webtools
from bilge_kagan import engine as engine_module
from bilge_kagan.engine import Engine
from bilge_kagan.library import LibraryService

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
    for _ in range(2):
        assert client.post("/api/library/upload?name=../../not.txt", content=b"kuantum").status_code == 200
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


def test_model_tried_with_a_new_runtime_is_not_loaded_twice(client, engine, monkeypatch):
    starts, start = [], llama.Server.start
    monkeypatch.setattr(llama.Server, "start", lambda self, *a: starts.append(self.name) or start(self, *a))
    engine._check_runtime("b13435-cpu")
    engine._load()
    assert starts == ["chat"] and engine.ctx and engine.chat.state == "ready"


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
