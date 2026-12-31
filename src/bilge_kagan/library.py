"""Kullanıcının belgeleri: local_library üzerine, arka planda indeksleyen ve arama yapan servis.

Metin indeksi ve vektörler ayrı adımlardır: dosyalar önce kelime aramasına girer, vektörler sonra ve yalnızca cevap
yazılmadığı sırada hesaplanır. Böylece büyük bir kütüphanede de ilk dakikalardan itibaren arama yapılabilir."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from local_library.servers import common
from local_library.servers.library import server as ll

from bilge_kagan import extract, ocr, pdfpage
from bilge_kagan.paths import home

SUFFIXES = {".pdf", ".docx", ".md", ".txt", *extract.READERS}
KINDS = "('pdf', 'text', 'office')"  # SQL: klasördeki dosyalar (bkz. _Library._upsert_doc)
CHECK_EVERY = 15  # saniye: klasörde değişiklik denetimi
MIN_LETTERS = 20  # daha az harfi olan parça (sayfa numarası, "ii") her sorguya benzeyebilir, sonuçlara girmez
SLICE = 1.0  # saniye: indeksleme bu aralıklarla aramalara yol verir


ll.TEXT_SUFFIXES.update(extract.READERS)  # klasör taramasının tanıdığı uzantılar


class _Library(ll.Library):
    def ensure_library(self) -> None:
        """Aramalar dosya beklemesin: indekslemeyi servisin iş parçacığı yapar."""

    @staticmethod
    def _extract(path: Path) -> tuple[list[tuple[str, str]], str, dict[str, int]]:
        if reader := extract.READERS.get(path.suffix.lower()):
            return reader(path), path.stem, {}
        return ll.Library._extract(path)

    def _upsert_doc(self, path: str, kind: str, *args, **kwargs) -> int:
        """extract.py'nin okuduğu türler "office" adıyla kaydedilir: aynı klasörü kullanan local-library bunları
        tanımaz ve "text" olsalardı silinmiş dosya sanıp indeksten atardı."""
        if kind == "text" and Path(path).suffix.lower() in extract.READERS:
            kind = "office"
        return super()._upsert_doc(path, kind, *args, **kwargs)

    def drop_missing(self, root: Path, found: set[str]) -> None:
        """Klasörden silinen "office" belgeleri; diğerlerini index_folder kendisi çıkarır."""
        prefix = f"{root}{os.sep}"
        for row in self.conn.execute("SELECT id, path FROM docs WHERE kind = 'office'").fetchall():
            if row["path"].startswith(prefix) and row["path"] not in found:
                self._delete_chunks(row["id"])
                self.conn.execute("DELETE FROM docs WHERE id = ?", (row["id"],))
        self.conn.commit()

    def search_in(self, query: str, doc_ids: list[int], k: int) -> list[dict]:
        """search'ün yalnızca verilen belgelerde arayan hâli; sıralama aynı yöntemle yapılır."""
        marks = ",".join("?" * len(doc_ids))
        matches = [common.fts_query(query), common.fts_phrases(query), common.fts_all(query)]
        if common.looks_turkish(query):
            matches += [common.fts_prefixes(query), common.fts_prefixes(query, all_words=True)]
        rankings = []
        for match in filter(None, matches):
            rows = self.conn.execute(
                f"""SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid
                    WHERE chunks_fts MATCH ? AND c.doc_id IN ({marks}) ORDER BY bm25(chunks_fts) LIMIT 50""",
                (match, *doc_ids),
            )
            rankings.append([r["id"] for r in rows])
        vectors = None if self.stale_model else self.embedder.embed([query], query=True)
        scores = {} if vectors is None else self._vectors.scores(vectors[0], self.embedder.model, doc_ids)
        ranked = common.rrf(*rankings, list(scores)[:50])[: max(k * 3, 20)]
        hits = [{**self._chunk(i), "score": scores.get(i)} for i in ranked]
        hits.sort(key=lambda h: ll.is_navigation(h["text"]))  # içindekiler sayfaları sona
        return ll.spread(hits, ll.PER_DOC)[:k]


class _Off(common.Embedder):
    """Embedding sunucusu yokken: yalnızca kelime araması."""

    def __init__(self) -> None:
        super().__init__("http://127.0.0.1:9", "yok")
        self.available = False


def free_name(folder: Path, name: str) -> Path:
    """Klasörde bu adla dosya varsa "ad (2).pdf" gibi boş bir ad."""
    path, n = folder / name, 2
    while path.exists():
        path = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return path


class LibraryService:
    def __init__(self, folder: Path, ocr_on: Callable[[], bool] = lambda: False):
        self.folder = folder
        self.ocr_on = ocr_on
        self.lock = threading.RLock()  # bir Library nesnesi aynı anda tek iş parçacığında kullanılır
        self.lib: _Library | None = None
        self.hold = threading.Event()  # cevap yazılırken vektör hesabı bekler
        self._server: tuple[str, str, str] = ("", "", "")
        self._gpu = False
        self._wake = threading.Event()
        self._closed = False
        self._thread: threading.Thread | None = None
        self._signature: object = None
        self._info = self._empty()

    @staticmethod
    def _empty() -> dict:
        return {
            "phase": "", "done": 0, "total": 0, "name": "", "files": 0, "chunks": 0, "embedded": 0, "eta": 0,
            "textless": [], "ocr_missing": False, "failed": [], "error": "",
        }  # fmt: skip

    # -- yaşam döngüsü -----------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="library", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    def change_folder(self, folder: Path) -> None:
        with self.lock:
            self.folder = folder
            if self.lib:
                self.lib.conn.close()
            self.lib, self._signature, self._info = None, None, self._empty()
        self.wake()

    def connect(self, url: str, key: str, model: str, gpu: bool = False) -> None:
        """Embedding sunucusunu bağlar; boş url kapatır. model, kuantizasyondan bağımsız addır: aynı modelin
        kuantizasyonlarının vektörleri birbiriyle karşılaştırılabilir."""
        with self.lock:
            self._server, self._gpu = (url, key, model), gpu
            if self.lib:
                self._set_embedder(self.lib)
        self.wake()

    def _set_embedder(self, lib: _Library) -> None:
        url, key, model = self._server
        lib.embedder = common.Embedder(f"{url}/v1", model, api_key=key) if url else _Off()
        if url:
            lib.stale_model = common.stored_embedding_model(lib.conn, lib.embedder)
            lib.conn.commit()

    def _open(self) -> _Library:
        with self.lock:
            if self.lib is None:
                self.folder.mkdir(parents=True, exist_ok=True)
                os.environ["LOCAL_LIBRARY_DIR"] = str(self.folder)
                # _Off ile açılır ki indeksteki model kaydı değişmesin; gerçek sunucu sonra bağlanır
                lib = _Library(zim_paths=[], embedder=_KeepModel(), embed_on_index=False)
                self._set_embedder(lib)
                self.lib = lib
            return self.lib

    # -- arka plan ---------------------------------------------------------------

    def _loop(self) -> None:
        while not self._closed:
            self._wake.clear()
            try:
                lib = self._open()
                self._index(lib)
                self._ocr(lib)
                self._embed(lib)
                self._info["error"] = ""
            except Exception as e:  # bozuk indeks, çıkarılmış disk: servis yaşasın, neden gösterilsin
                if not self._closed:
                    self._info["error"] = f"Kütüphane okunamadı: {e}"
            self._info["phase"] = ""
            self._wake.wait(CHECK_EVERY)

    def _index(self, lib: _Library) -> None:
        files = ll.library_files(self.folder)
        signature = (lib, [(str(p), st.st_mtime, st.st_size) for p, st in files])
        if signature == self._signature:
            return

        def report(done: int, total: int, name: str) -> None:
            self._info.update(done=done, total=total, name=name)

        pending = 1
        while pending and not self._closed and lib is self.lib:
            with self.lock:
                if lib is not self.lib:
                    return
                pending = lib.index_folder(str(self.folder), budget=SLICE, progress=report)["pending"]
                self._count(lib)
            self._info["phase"] = "indexing" if pending else ""
        with self.lock:
            if lib is not self.lib:
                return
            root = self.folder.resolve()
            lib.drop_missing(root, {str(root / p.relative_to(self.folder)) for p, _ in files})
            self._count(lib)
            known = {r[0] for r in lib.conn.execute("SELECT path FROM docs")}
            self._info["failed"] = [p.name for p, _ in files if str(root / p.relative_to(self.folder)) not in known]
            self._info["textless"] = [ll.display_path(p) for p in lib.textless(self.folder)]
        self._signature = signature

    def _paused(self, lib: _Library) -> bool:
        """Arka plan işi yarıda kesilmeli: cevap yazılıyor, klasör değişti ya da uygulama kapanıyor."""
        return self._closed or self.hold.is_set() or self._wake.is_set() or lib is not self.lib

    def _ocr(self, lib: _Library) -> None:
        """Metni olmayan PDF'leri sayfa sayfa tanır ve metinlerini indekse ekler. Sayfalar ocr.sqlite'ta saklanır:
        yarım kalan belge kaldığı yerden sürer, indeks yeniden kurulursa baştan tanınmaz."""
        if not self._info["textless"] or not self.ocr_on():
            return
        with closing(common.connect(home() / "ocr.sqlite")) as cache:
            cache.execute(  # page 0: belge bitti, text sayfa sayısıdır
                "CREATE TABLE IF NOT EXISTS pages (path TEXT, mtime REAL, page INTEGER, text TEXT, "
                "PRIMARY KEY (path, mtime, page))"
            )
            with self.lock:
                if lib is not self.lib:
                    return
                docs = [
                    lib.conn.execute("SELECT id, path, mtime FROM docs WHERE path = ?", (path,)).fetchone()
                    for path in lib.textless(self.folder)
                ]
            for doc in docs:
                key = (doc["path"], doc["mtime"])
                rows = cache.execute("SELECT page, text FROM pages WHERE path = ? AND mtime = ?", key)
                pages = {r["page"]: r["text"] for r in rows}
                if 0 not in pages and not self._recognize(lib, cache, key, pages):
                    return
                texts = [pages[n] for n in range(1, int(pages[0]) + 1)]
                if any(t.strip() for t in texts):
                    self._add_recognized(lib, doc["id"], texts)

    def _recognize(self, lib: _Library, cache: sqlite3.Connection, key: tuple[str, float], pages: dict) -> bool:
        """Belgenin kalan sayfalarını tanıyıp pages'e ekler; yarıda kesildiyse False."""
        self._info["ocr_missing"] = not ocr.available()
        if self._info["ocr_missing"]:
            return False
        path = Path(key[0])
        total = ocr.page_count(path)
        for n in [*range(1, total + 1), 0]:
            if n in pages:
                continue
            if self._paused(lib):
                return False
            if n:
                self._info.update(phase="ocr", done=n - 1, total=total, name=path.name)
            pages[n] = ocr.read_page(path, n) if n else str(total)
            cache.execute("INSERT INTO pages VALUES (?, ?, ?, ?)", (*key, n, pages[n]))
            cache.commit()
        cache.execute("DELETE FROM pages WHERE path = ? AND mtime != ?", key)  # belgenin eski hâli
        cache.commit()
        return True

    def _add_recognized(self, lib: _Library, doc_id: int, pages: list[str]) -> None:
        pages = ll.strip_running_lines(pages, ll.running_lines(pages))
        items = [(f"page {n}", chunk) for n, text in enumerate(pages, 1) for chunk in ll.chunk_text(text)]
        with self.lock:
            if lib is not self.lib:
                return
            lib._add_chunks(doc_id, items)
            self._count(lib)
            self._info["textless"] = [ll.display_path(p) for p in lib.textless(self.folder)]

    def _count(self, lib: _Library) -> None:
        files = lib.conn.execute(f"SELECT COUNT(*) FROM docs WHERE kind IN {KINDS}").fetchone()[0]
        chunks, embedded = lib.conn.execute("SELECT COUNT(*), COUNT(embedding) FROM chunks").fetchone()
        self._info.update(files=files, chunks=chunks, embedded=embedded)

    def _embed(self, lib: _Library) -> None:
        embedder = lib.embedder
        if not embedder.available and self._server[0]:
            embedder.available = True  # önceki istek başarısız olmuş olabilir: yeniden dene
        if not embedder.available:
            return
        if lib.stale_model:  # vektörler başka bir modelden: yeniden hesaplanır
            with self.lock:
                lib.reembed(stop=lambda: True)

        began = time.monotonic()

        def report(done: int, total: int) -> None:
            eta = round((time.monotonic() - began) / done * (total - done))
            self._info.update(phase="embedding", embedded=self._info["chunks"] - (total - done), eta=eta)

        # küçük gruplar: araya giren arama sorgusu uzun beklemesin
        lib.embed_missing(batch=32 if self._gpu else 4, progress=report, stop=lambda: self._paused(lib))
        with self.lock:
            if lib is self.lib:
                self._count(lib)

    # -- belgeler ----------------------------------------------------------------

    def documents(self) -> list[dict]:
        """İndeksteki belgeler; path klasöre göredir. Kendi bağlantısını kullanır ki indeksleme sürerken beklemesin."""
        conn = common.connect(self._open().db_path)
        try:
            rows = conn.execute(
                f"""SELECT d.path, d.title, d.size, COUNT(c.id) AS chunks
                    FROM docs d LEFT JOIN chunks c ON c.doc_id = d.id WHERE d.kind IN {KINDS} GROUP BY d.id"""
            ).fetchall()
        finally:
            conn.close()
        files = [{**dict(r), "path": ll.display_path(r["path"])} for r in rows]
        return sorted(files, key=lambda f: f["path"].casefold())

    def _docs(self, docs: list[str]) -> list[dict]:
        """Seçilen belgelerin indeksteki kayıtları; silinmiş ya da taşınmış olanlar atlanır."""
        root, conn = self.folder.resolve(), self._open().conn
        rows = [
            conn.execute("SELECT id, path, title FROM docs WHERE path = ?", (str((root / d).resolve()),)).fetchone()
            for d in docs
        ]
        if not any(rows):
            raise ValueError("Seçtiğiniz belge kütüphanede bulunamadı. Silinmiş ya da taşınmış olabilir.")
        return [dict(r) for r in rows if r]

    def chunks_of(self, docs: list[str]) -> list[dict]:
        """Belgelerin bütün parçaları okuma sırasıyla; alanlar search'ünkü gibi."""
        out = []
        with self.lock:
            for doc in self._docs(docs):
                for r in self._open().conn.execute(
                    "SELECT id, locator, text FROM chunks WHERE doc_id = ? ORDER BY ord", (doc["id"],)
                ):
                    out.append({
                        "id": r["id"], "title": doc["title"], "path": ll.display_path(doc["path"]),
                        "page": _page(r["locator"]), "text": r["text"],
                    })  # fmt: skip
        return out

    def path_of(self, doc: str) -> Path:
        with self.lock:
            return self._checked(self._docs([doc])[0]["path"])

    # -- arama -------------------------------------------------------------------

    def search(self, query: str, k: int, docs: list[str] | None = None) -> list[dict]:
        """Bulunan parçalar: id, title, path, page (PDF sayfası, slayt ya da None), text, score (kosinüs ya da None).
        docs verilirse yalnızca o belgelerde aranır."""
        lib = self._open()
        with self.lock:
            if docs:
                hits = lib.search_in(query, [d["id"] for d in self._docs(docs)], 2 * k)
            else:
                hits = lib.search(query, k=2 * k, sources="library,office")
        hits = [h for h in hits if len(re.findall(r"[^\W\d_]", h["text"])) >= MIN_LETTERS][:k]
        return [
            {
                "id": h["id"],
                "title": h["title"],
                "path": ll.display_path(h["path"]),
                "page": _page(h["locator"]),
                "text": h["text"],
                "score": h["score"],
            }
            for h in hits
        ]

    @staticmethod
    def relevant(query: str, hit: dict, minimum: float) -> bool:
        """Otomatik modda sonucun soruyla ilgili sayılması: yeterli benzerlik; vektörü olmayan parçada sorunun en az
        iki konu kelimesi ve hepsi geçmeli (kelimeler ilk altı harfleriyle aranır: entropinin = entropi)."""
        if hit["score"] is not None:
            return hit["score"] >= minimum
        words = {w for w in common._words(query) if len(w) > 2 and w not in common.STOP_WORDS}
        text = " " + " ".join(common._words(hit["text"]))
        return len(words) >= 2 and all(f" {w[: common.PREFIX_LETTERS]}" in text for w in words)

    def read(self, chunk: int) -> str:
        with self.lock:
            return ll.read_text(self._open(), chunk, 1, 2)

    def passage(self, chunk: int) -> dict:
        """Kaynak paneli: parça ve çevresi; PDF'te sayfası ve belgenin sayfa sayısı da."""
        with self.lock:
            hit = self._open().read_chunk(chunk)
        found = {"text": hit["text"], "page": None, "pages": 0}
        if hit["kind"] == "pdf" and Path(hit["path"]).is_file():
            found.update(page=_page(hit["locator"]), pages=ocr.page_count(Path(hit["path"])))
        return found

    def page_image(self, chunk: int, number: int, quote: str) -> bytes:
        path = self.file_of(chunk)
        if path.suffix.lower() != ".pdf":
            raise ValueError("Yalnızca PDF sayfaları gösterilebilir.")
        return pdfpage.view(path, number, quote)

    def file_of(self, chunk: int) -> Path:
        with self.lock:
            return self._checked(self._open().read_chunk(chunk)["path"])

    @staticmethod
    def _checked(file: str) -> Path:
        path = Path(file)
        if path.suffix.lower() not in SUFFIXES or not path.is_file():
            raise ValueError("Dosya bulunamadı.")
        return path

    # -- dosya ekleme ------------------------------------------------------------

    def add_files(self, paths: list[Path]) -> int:
        added = 0
        for path in paths:
            if path.suffix.lower() in SUFFIXES and path.is_file():
                with self.receive(path.name) as out, path.open("rb") as src:
                    shutil.copyfileobj(src, out)
                added += 1
        self.wake()
        return added

    @contextmanager
    def receive(self, name: str) -> Iterator:
        """Eklenen dosyanın yazılacağı akış; yarım kalırsa kütüphanede iz bırakmaz."""
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(name).name).strip(". ")
        if Path(name).suffix.lower() not in SUFFIXES:
            raise ValueError("Yalnızca PDF, DOCX, PPTX, XLSX, EPUB, HTML, MD ve TXT dosyaları eklenebilir.")
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / f"{name}.ekleniyor"
        try:
            with tmp.open("wb") as f:
                yield f
            os.replace(tmp, free_name(self.folder, name))
        finally:
            tmp.unlink(missing_ok=True)

    def status(self) -> dict:
        return {**self._info, "dir": str(self.folder)}


class _KeepModel(_Off):
    """Library açılırken indekste kayıtlı modelin adını korur (stored_embedding_model adı karşılaştırıp yazar)."""

    def __init__(self) -> None:
        super().__init__()
        path = common.data_dir() / "library.sqlite"
        if path.is_file():
            conn = common.connect(path)
            try:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'meta'").fetchone():
                    row = conn.execute("SELECT value FROM meta WHERE key = 'embedding_model'").fetchone()
                    self.model = row["value"] if row else self.model
            finally:
                conn.close()


def _page(locator: str | None) -> int | None:
    m = re.fullmatch(r"page (\d+)", locator or "")
    return int(m.group(1)) if m else None
