"""Arayüzün kullandığı yerel HTTP API'si. Yalnızca 127.0.0.1'i dinler ve her istekte oturum çerezini ister: başka
bir program ya da tarayıcıda açık bir web sayfası uygulamayı kullanamaz."""

from __future__ import annotations

import csv
import json
import os
import re
import secrets
import subprocess
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from bilge_kagan import __version__
from bilge_kagan.agent import MIN_SCORE, wants_summary
from bilge_kagan.engine import Busy, Engine
from bilge_kagan.library import SUFFIXES
from bilge_kagan.paths import UI, home
from bilge_kagan.store import anki, markdown, read_cards

COOKIE = "bilge_kagan"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
MAX_UPLOAD = 2 * 1024**3
SAVED_AS = {".md": "Markdown", ".txt": "Metin", ".sqlite": "Yedek"}  # kaydetme penceresindeki dosya türleri


class Guard:
    """Host, çerez ve Origin denetimi. İlk açılıştaki /?token=… isteği çerezi kurar."""

    def __init__(self, app, token: str):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        origin = request.headers.get("origin")
        if host != "127.0.0.1" or (origin and origin != f"http://{request.headers['host']}"):
            return await Response("yasak", 403)(scope, receive, send)
        given = request.query_params.get("token")
        if scope["path"] == "/" and given and secrets.compare_digest(given, self.token):
            response = RedirectResponse("/", 303)
            response.set_cookie(COOKIE, self.token, httponly=True, samesite="strict")
            return await response(scope, receive, send)
        if not secrets.compare_digest(request.cookies.get(COOKIE, ""), self.token):
            return await Response("yasak", 403)(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                message["headers"] += [
                    (b"content-security-policy", CSP.encode()),
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                ]
            await send(message)

        return await self.app(scope, receive, send_with_headers)


class Dialogs:
    """Windows'un dosya ve klasör seçme pencereleri; app.py pencere açılınca doldurur."""

    def __init__(self) -> None:
        self.file: Callable[[tuple[str, ...], bool], list[str]] = lambda types, many: []
        self.folder: Callable[[], str] = lambda: ""
        self.save: Callable[[str], str] = lambda name: ""  # önerilen adla kaydedilecek yer
        self.flash: Callable[[], None] = lambda: None  # görev çubuğundaki simgeyi yakıp söndürür


def create(engine: Engine, token: str, dialogs: Dialogs | None = None) -> Guard:
    dialogs = dialogs or Dialogs()

    def action(fn: Callable) -> Callable:
        """İş parçacığında çalışan bir işlem: fn(gövde, istek). ValueError ve Busy kullanıcıya 400 olarak döner."""

        async def endpoint(request: Request) -> Response:
            raw = await request.body()
            try:
                body = json.loads(raw) if raw else {}
                return JSONResponse(await run_in_threadpool(fn, body, request) or {})
            except (ValueError, Busy, FileNotFoundError) as e:
                return JSONResponse({"error": str(e)}, 400)
            except KeyError as e:
                return JSONResponse({"error": f"bulunamadı: {e}"}, 404)

        return endpoint

    # -- durum ve ayarlar ----------------------------------------------------

    def state(body, request):
        return {**engine.state(), "version": __version__}

    def settings(body, request):
        engine.update_settings(body)

    def preview(body, request):
        return engine.preview(body)

    def setup(body, request):
        if request.method == "GET":
            return engine.setup_plan()
        engine.setup()

    def skip_setup(body, request):
        engine.skip_setup()

    def choose_folder(body, request):
        """Model ya da kütüphane klasörünü değiştirir."""
        key = body["key"]
        if key not in ("models_dir", "library_dir"):
            raise ValueError("geçersiz klasör")
        if folder := dialogs.folder():
            engine.update_settings({key: folder})

    def restart(body, request):
        engine.close_servers()
        engine.start()

    def load(body, request):
        engine.start()

    def eject(body, request):
        engine.eject()

    def use_remote(body, request):
        key = body.get("key")
        engine.use_remote(str(body.get("url") or ""), None if key is None else str(key))

    def use_local(body, request):
        engine.use_local()

    def open_logs(body, request):
        os.startfile(home() / "logs")

    def show(body, request):
        """İndirilenleri Dosya Gezgini'nde gösterir: {"model": kimlik} dosyayı seçili açar, {} llama.cpp klasörünü."""
        if "model" in body:
            path = Path(engine.models.get(body["model"])["path"])
            if not path.is_file():
                path = path.with_name(path.name + ".part")  # yarım kalan indirme
            if not path.is_file():
                raise ValueError("Dosya bulunamadı.")
            subprocess.Popen(f'explorer.exe /select,"{path}"')
        else:
            active = engine.runtime.active()
            folder = engine.runtime.root / (active["id"] if active else "")
            os.startfile(folder if folder.is_dir() else engine.runtime.root)

    # -- modeller ve llama.cpp -----------------------------------------------

    def model(body, request):
        model_id, what = request.path_params["id"], request.path_params["action"]
        if what == "download":
            engine.models.download(model_id)
        elif what == "update":
            engine.update_model(model_id)
        elif what == "pause":
            engine.jobs.pause(f"model:{model_id}")
        elif what == "delete":
            cfg = engine.config()
            if model_id in (cfg["chat_model"], cfg["embed_model"]) and engine.models.get(model_id)["installed"]:
                raise ValueError("Bu model kullanılıyor. Önce başka bir model seçin.")
            engine.models.delete(model_id)
        elif what == "use":
            kind = engine.models.get(model_id)["kind"]
            engine.update_settings(
                {"chat_model": model_id, "remote_on": False} if kind == "chat" else {"embed_model": model_id}
            )

    def scan(body, request):
        return {"found": engine.models.scan()}

    def check_models(body, request):
        return {"updates": engine.models.check()}

    def add_local(body, request):
        for path in dialogs.file(("GGUF (*.gguf)",), False):
            engine.choose_model(path, body.get("kind", ""))

    def runtime(body, request):
        what = request.path_params["action"]
        if what == "pause":
            engine.jobs.pause("runtime")
        elif what == "rollback":
            engine.rollback()
        else:
            engine.install_runtime(latest=what == "update")

    # -- kütüphane -----------------------------------------------------------

    def library_open(body, request):
        folder = engine.settings.library_dir()
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(folder)

    def library_add(body, request):
        types = (f"Belgeler ({';'.join(f'*{s}' for s in sorted(SUFFIXES))})",)
        return {"added": engine.library.add_files([Path(p) for p in dialogs.file(types, True)])}

    async def library_upload(request: Request) -> Response:
        """Sürüklenip bırakılan dosya: gövde dosyanın kendisidir."""
        try:
            with engine.library.receive(request.query_params.get("name", "")) as f:
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise ValueError("Dosya çok büyük.")
                    f.write(chunk)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, 400)
        engine.library.wake()
        return JSONResponse({"path": f.name})

    def library_files(body, request):
        return {"files": engine.library.documents()}

    def library_delete(body, request):
        engine.library.delete(str(body.get("doc") or ""))

    def library_search(body, request):
        return engine.library.find(request.query_params.get("q", "")[:300], 20, MIN_SCORE)

    def passage(body, request):
        return engine.library.passage(int(request.path_params["chunk"]))

    def page_image(request: Request) -> Response:
        """PDF sayfasının görüntüsü; q'daki cümleye en çok uyan yer işaretlidir."""
        chunk, number = int(request.path_params["chunk"]), int(request.path_params["page"])
        try:
            image = engine.library.page_image(chunk, number, request.query_params.get("q", "")[:1000])
        except (ValueError, OSError, RuntimeError) as e:  # RuntimeError: PDFium'un açamadığı dosya
            return JSONResponse({"error": str(e)}, 400)
        return Response(image, media_type="image/png")

    def saved(body, request):
        """Belge koleksiyonları ve hazır istemler."""
        kind = request.path_params["kind"]
        if kind not in ("collection", "prompt"):
            raise ValueError("geçersiz tür")
        if request.method != "GET":
            name = " ".join(str(body.get("name") or "").split())[:80]
            if not name:
                raise ValueError("Bir ad yazın.")
            if request.method == "DELETE":
                engine.store.forget(kind, name)
            else:
                data = doc_list(body) if kind == "collection" else str(body.get("text") or "").strip()
                if not data:
                    raise ValueError("Kaydedilecek bir şey yok.")
                engine.store.save(kind, name, data)
        return {"items": engine.store.saved(kind)}

    def open_source(body, request):
        """Kaynağı varsayılan programda açar: kütüphanedeki dosya ya da web adresi."""
        if "chunk" in body:
            os.startfile(engine.library.file_of(int(body["chunk"])))
        elif "doc" in body:
            os.startfile(engine.library.path_of(str(body["doc"])))
        elif str(body.get("url", "")).startswith(("http://", "https://")):
            webbrowser.open(body["url"])
        else:
            raise ValueError("açılamadı")

    # -- sohbet --------------------------------------------------------------

    def doc_list(body) -> list[str]:
        docs = body.get("docs") or []
        if not isinstance(docs, list) or not all(isinstance(d, str) for d in docs):
            raise ValueError("geçersiz belge listesi")
        return docs

    def chats(body, request):
        query = request.query_params.get("q", "").strip()
        return {"chats": engine.store.search(query) if query else engine.store.chats()}

    def chat(body, request):
        chat_id = int(request.path_params["id"])
        if request.method == "DELETE":
            return engine.store.delete(chat_id)
        if request.method == "PATCH":
            if "docs" in body:
                engine.store.set_docs(chat_id, doc_list(body))
            if "pinned" in body:
                engine.store.pin(chat_id, body["pinned"] is True)
            if "title" in body:
                engine.store.rename(chat_id, str(body["title"]))
            return None
        messages = engine.store.messages(chat_id)
        for m in messages:
            m["data"].pop("trace", None)
        return {"messages": messages, "plain": engine.store.is_plain(chat_id), "docs": engine.store.docs(chat_id)}

    def copy_chat(body, request):
        return {"id": engine.store.copy(int(request.path_params["id"]), int(body.get("answers") or 0))}

    def notify(body, request):
        """Uzun iş, pencere arkadayken bitti."""
        dialogs.flash()

    def export(body, request):
        """Sohbeti kullanıcının seçtiği yere Markdown olarak yazar; vazgeçerse saved boştur."""
        chat_id = int(request.path_params["id"])
        title = engine.store.title(chat_id)
        return save_as(title, ".md", markdown(title, engine.store.messages(chat_id)))

    def ask_path(title: str, suffix: str) -> str:
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", title).strip(" .…") or "Bilge Kağan"
        return dialogs.save(name + suffix)

    def save_as(title: str, suffix: str, text: str) -> dict:
        path = ask_path(title, suffix)
        if path:
            Path(path).write_text(text, encoding="utf-8")
        return {"saved": path}

    def backup(body, request):
        path = ask_path(f"Bilge Kağan yedek {time.strftime('%Y-%m-%d')}", ".sqlite")
        if path:
            engine.store.backup(Path(path))
        return {"saved": path}

    def restore(body, request):
        chosen = dialogs.file((f"{SAVED_AS['.sqlite']} (*.sqlite)",), False)
        if chosen:
            engine.restore(Path(chosen[0]))
        return {"restored": bool(chosen)}

    # -- bilgi kartları ------------------------------------------------------

    def filled(body, key: str, limit: int) -> str:
        value = str(body.get(key) or "").strip()[:limit]
        if not value:
            raise ValueError("Boş bırakılamaz.")
        return value

    def decks(body, request):
        return {"decks": engine.store.decks(), "studied": engine.store.studied()}

    def due_cards(body, request):
        return {"cards": engine.store.due_cards()}

    def deck(body, request):
        deck_id = int(request.path_params["id"])
        if request.method == "DELETE":
            engine.store.delete_deck(deck_id)
        elif request.method == "PATCH":
            engine.store.rename_deck(deck_id, filled(body, "name", 120))
        else:
            return engine.store.deck(deck_id)

    def import_deck(body, request):
        """Anki'den metin olarak dışa aktarılmış ya da CSV dosyasından yeni deste."""
        chosen = dialogs.file(("Kart dosyası (*.txt;*.csv;*.tsv)",), False)
        if not chosen:
            return {"deck": None, "count": 0}
        path = Path(chosen[0])
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1254", "replace")  # Excel'in Türkçe Windows'ta yazdığı CSV
        try:
            cards = read_cards(text)
        except csv.Error as e:
            raise ValueError("Bu dosyada kart bulunamadı.") from e
        if not cards:
            raise ValueError("Bu dosyada kart bulunamadı. Her satırda soru ve cevap iki ayrı sütunda olmalı.")
        return {"deck": engine.store.import_deck(path.stem[:120], cards), "count": len(cards)}

    def export_deck(body, request):
        """Desteyi Anki'ye aktarılabilen bir metin dosyası olarak yazar."""
        found = engine.store.deck(int(request.path_params["id"]))
        return save_as(found["name"], ".txt", anki(found["cards"]))

    def card(body, request):
        card_id = int(request.path_params["id"])
        if request.method == "DELETE":
            engine.store.delete_card(card_id)
        elif "known" in body:
            engine.store.grade(card_id, body["known"] is True)
        else:
            engine.store.edit_card(card_id, filled(body, "question", 1000), filled(body, "answer", 4000))

    def add_card(body, request):
        """Kullanıcının yazdığı ya da sohbetten aldığı kart; deck boşsa name adıyla yeni deste açılır."""
        question, answer = filled(body, "question", 1000), filled(body, "answer", 4000)
        given = body.get("source") or {}
        source = {k: given[k] for k in ("type", "title", "url", "chunk", "path", "page") if k in given}
        if deck_id := body.get("deck"):
            engine.store.deck(int(deck_id))  # yoksa KeyError
        else:
            deck_id = engine.store.add_deck(filled(body, "name", 120), [])
        engine.store.add_card(int(deck_id), question, answer, source)
        return {"deck": deck_id}

    async def make_cards(request: Request) -> Response:
        body = await request.json()

        def events():
            try:
                docs, deck_id, count = doc_list(body), body.get("deck"), body.get("count")
                if not docs and not deck_id:
                    raise ValueError("Önce belge seçin.")
                if not isinstance(count, int) or not 1 <= count <= 100:
                    raise ValueError("geçersiz kart sayısı")
                yield from engine.make_cards(docs, count, int(deck_id) if deck_id else None)
            except (Busy, ValueError) as e:
                yield {"type": "error", "text": str(e)}
            except KeyError:
                yield {"type": "error", "text": "Deste bulunamadı."}

        return stream(events())

    def stream(events) -> Response:
        lines = (json.dumps(e, ensure_ascii=False) + "\n" for e in events)
        return StreamingResponse(lines, media_type="application/x-ndjson")

    def stop(body, request):
        engine.stop_answer()

    def update(body, request):
        what = request.path_params["action"]
        if what == "check":
            engine.updates.check()
        elif what == "install":
            engine.updates.install()
        elif what == "pause":
            engine.jobs.pause("app-update")

    def wake(body, request):
        engine.wake()

    async def ask(request: Request) -> Response:
        body = await request.json()

        def events():
            chat_id, text = body.get("chat"), str(body.get("text") or "").strip()
            again = bool(chat_id and body.get("again"))
            try:
                if not text and not again:
                    raise Busy("Boş mesaj gönderilemez.")
                if not chat_id:
                    docs = doc_list(body)
                    chat_id = engine.store.create(text, body.get("plain") is True, docs)
                    if docs and wants_summary(text):  # hepsinin adı "Bu belgeyi özetle" olmasın
                        engine.store.rename(chat_id, f"Özet: {Path(docs[0]).stem}")
                yield {"type": "chat", "id": int(chat_id)}
                yield from engine.answer(int(chat_id), text, again)
            except (Busy, ValueError) as e:
                yield {"type": "busy", "text": str(e)}

        return stream(events())

    async def index(request: Request) -> Response:
        return Response((UI / "index.html").read_text(encoding="utf-8"), media_type="text/html")

    def post(path: str, fn: Callable) -> Route:
        return Route(path, action(fn), methods=["POST"])

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/state", action(state)),
            post("/api/settings", settings),
            post("/api/preview", preview),
            Route("/api/setup", action(setup), methods=["GET", "POST"]),
            post("/api/setup/skip", skip_setup),
            post("/api/folder", choose_folder),
            post("/api/restart", restart),
            post("/api/load", load),
            post("/api/eject", eject),
            post("/api/remote", use_remote),
            post("/api/remote/off", use_local),
            post("/api/logs", open_logs),
            post("/api/show", show),
            post("/api/models/add", add_local),
            post("/api/models/scan", scan),
            post("/api/models/check", check_models),
            post("/api/models/{id}/{action}", model),
            post("/api/runtime/{action}", runtime),
            post("/api/update/{action}", update),
            post("/api/library/open", library_open),
            post("/api/library/add", library_add),
            post("/api/library/delete", library_delete),
            Route("/api/library/files", action(library_files)),
            Route("/api/library/search", action(library_search)),
            Route("/api/library/upload", library_upload, methods=["POST"]),
            Route("/api/passage/{chunk:int}", action(passage)),
            Route("/api/passage/{chunk:int}/{page:int}", page_image),
            Route("/api/saved/{kind}", action(saved), methods=["GET", "POST", "DELETE"]),
            post("/api/open", open_source),
            Route("/api/chats", action(chats)),
            Route("/api/chats/{id:int}", action(chat), methods=["GET", "PATCH", "DELETE"]),
            post("/api/chats/{id:int}/export", export),
            post("/api/chats/{id:int}/copy", copy_chat),
            post("/api/notify", notify),
            Route("/api/decks", action(decks)),
            post("/api/decks/import", import_deck),
            Route("/api/decks/make", make_cards, methods=["POST"]),
            Route("/api/decks/{id:int}", action(deck), methods=["GET", "PATCH", "DELETE"]),
            post("/api/decks/{id:int}/export", export_deck),
            post("/api/cards", add_card),
            Route("/api/cards/due", action(due_cards)),
            Route("/api/cards/{id:int}", action(card), methods=["PATCH", "DELETE"]),
            Route("/api/ask", ask, methods=["POST"]),
            post("/api/backup", backup),
            post("/api/restore", restore),
            post("/api/stop", stop),
            post("/api/wake", wake),
            Mount("/ui", StaticFiles(directory=UI)),
        ]
    )
    return Guard(app, token)
