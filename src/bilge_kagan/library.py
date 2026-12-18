"""Kullanıcının belgeleri: local_library üzerine, arka planda indeksleyen ve arama yapan servis.

Metin indeksi ve vektörler ayrı adımlardır: dosyalar önce kelime aramasına girer, vektörler sonra ve yalnızca cevap
yazılmadığı sırada hesaplanır. Böylece büyük bir kütüphanede de ilk dakikalardan itibaren arama yapılabilir."""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from local_library.servers import common
from local_library.servers.library import server as ll

SUFFIXES = {".pdf", ".docx", ".md", ".txt"}
CHECK_EVERY = 15  # saniye: klasörde değişiklik denetimi
MIN_LETTERS = 20  # daha az harfi olan parça (sayfa numarası, "ii") her sorguya benzeyebilir, sonuçlara girmez
SLICE = 1.0  # saniye: indeksleme bu aralıklarla aramalara yol verir


class _Library(ll.Library):
    def ensure_library(self) -> None:
        """Aramalar dosya beklemesin: indekslemeyi servisin iş parçacığı yapar."""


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
    def __init__(self, folder: Path):
        self.folder = folder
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
            "textless": [], "failed": [], "error": "",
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
            known = {r[0] for r in lib.conn.execute("SELECT path FROM docs")}
            root = self.folder.resolve()
            self._info["failed"] = [p.name for p, _ in files if str(root / p.relative_to(self.folder)) not in known]
            self._info["textless"] = [ll.display_path(p) for p in lib.textless(self.folder)]
        self._signature = signature

    def _count(self, lib: _Library) -> None:
        files = lib.conn.execute("SELECT COUNT(*) FROM docs WHERE kind IN ('pdf', 'text')").fetchone()[0]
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

        def stop() -> bool:
            return self._closed or self.hold.is_set() or self._wake.is_set() or lib is not self.lib

        # küçük gruplar: araya giren arama sorgusu uzun beklemesin
        lib.embed_missing(batch=32 if self._gpu else 4, progress=report, stop=stop)
        with self.lock:
            if lib is self.lib:
                self._count(lib)

    # -- arama -------------------------------------------------------------------

    def search(self, query: str, k: int) -> list[dict]:
        """Bulunan parçalar: id, title, path, page (PDF sayfası ya da None), text, score (kosinüs ya da None)."""
        lib = self._open()
        with self.lock:
            hits = lib.search(query, k=2 * k, sources="library")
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
        """Kaynak panelindeki metin: parça ve çevresi."""
        with self.lock:
            return {"text": self._open().read_chunk(chunk)["text"]}

    def file_of(self, chunk: int) -> Path:
        with self.lock:
            path = Path(self._open().read_chunk(chunk)["path"])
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
            raise ValueError("Yalnızca PDF, DOCX, MD ve TXT dosyaları eklenebilir.")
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
