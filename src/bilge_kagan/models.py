"""Model listesi: katalogdaki Kagan-Bilge modelleri ve kullanıcının eklediği yerel GGUF dosyaları."""

from __future__ import annotations

import hashlib
import json
import os
from functools import cache
from pathlib import Path

from bilge_kagan.downloads import BLOCK, DownloadError, Job, Jobs, Paused, fetch
from bilge_kagan.paths import PACKAGE
from bilge_kagan.settings import Settings


@cache
def catalog() -> dict:
    return json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))


def builtin(model_id: str) -> dict | None:
    return next((m for m in catalog()["models"] if m["id"] == model_id), None)


def hub_folders() -> list[Path]:
    """Hugging Face'in indirme klasörleri."""
    env = os.environ.get
    places = [env("HF_HUB_CACHE"), env("HUGGINGFACE_HUB_CACHE"), env("HF_HOME") and os.path.join(env("HF_HOME"), "hub")]
    found = [Path(p) for p in places if p] or [Path.home() / ".cache" / "huggingface" / "hub"]
    return [p for p in found if p.is_dir()]


class Models:
    def __init__(self, settings: Settings, jobs: Jobs):
        self.settings, self.jobs = settings, jobs
        self.chosen: dict[str, Path] = {}  # kullanıcının gösterdiği, henüz doğrulanmamış katalog dosyaları
        self.rejected: set[Path] = set()  # özeti tutmayanlar
        self.found: dict[str, Path] = {}
        self.find()

    def find(self) -> None:
        """İndirilmemiş katalog modellerini Hugging Face klasöründe arar. Adı ve boyutu tutan dosya aday olur;
        özeti, kullanılmadan önce download() doğrular."""
        found = {}
        folders = hub_folders()
        for m in catalog()["models"]:
            if self.get(m["id"])["installed"]:
                continue
            paths = [self.chosen[m["id"]]] if m["id"] in self.chosen else []
            paths += [p for folder in folders for p in folder.glob(f"models--*/snapshots/*/{m['file']}")]
            for path in paths:
                if path not in self.rejected and path.is_file() and path.stat().st_size == m["size"]:
                    found[m["id"]] = path
                    break
        self.found = found

    def get(self, model_id: str) -> dict:
        """Modelin kaydı; "path" dosyanın yeri, "installed" yerinde olup olmadığı."""
        if m := builtin(model_id):
            path = self.settings.models_dir() / m["file"]
            other = self.settings["model_files"].get(model_id)
            external = bool(other) and not path.is_file() and Path(other).is_file()
            if external:
                path = Path(other)
            return {**m, "path": str(path), "installed": path.is_file(), "local": False, "external": external}
        for m in self.settings["local_models"]:
            if m["id"] == model_id:
                path = Path(m["path"])
                size = path.stat().st_size if path.is_file() else 0
                return {**m, "kind": "chat", "quant": "", "size": size, "installed": path.is_file(), "local": True}
        raise KeyError(model_id)

    def all(self) -> list[dict]:
        ids = [m["id"] for m in catalog()["models"]] + [m["id"] for m in self.settings["local_models"]]
        out = []
        for model_id in ids:
            m = self.get(model_id)
            part = Path(m["path"] + ".part")
            m["partial"] = part.stat().st_size if not m["installed"] and part.is_file() else 0
            m["found"] = str(self.found.get(model_id, "")) if not m["installed"] else ""
            out.append(m)
        return out

    def download(self, model_id: str) -> Job:
        """Bilgisayarda dosyası bulunduysa onu doğrulayıp yerinde kullanır, yoksa indirir."""
        self.find()
        m, found = self.get(model_id), self.found.get(model_id)
        if m["local"]:
            raise ValueError("Yerel model indirilmez.")

        def work(job: Job) -> None:
            if found:
                job.step = "Bilgisayardaki dosya doğrulanıyor"
                self._adopt(m, found, job)
                return
            job.step = "İndiriliyor"
            if not m["installed"]:
                fetch(m["url"], Path(m["path"]), m["sha256"], m["size"], job.stop, job.progress)
            job.progress(m["size"])

        return self.jobs.start(f"model:{model_id}", m["size"], work)

    def _adopt(self, m: dict, path: Path, job: Job) -> None:
        digest, done = hashlib.sha256(), 0
        with path.open("rb") as f:
            while block := f.read(BLOCK):
                if job.stop.is_set():
                    raise Paused
                digest.update(block)
                done += len(block)
                job.progress(done)
        if digest.hexdigest() != m["sha256"]:
            self.rejected.add(path)
            self.chosen.pop(m["id"], None)
            self.find()
            raise DownloadError(f"{path} bozuk ya da farklı bir model. Yeniden deneyince model indirilecek.")
        self.settings.update({"model_files": {**self.settings["model_files"], m["id"]: str(path)}})
        self.find()

    def choose(self, path: str, kind: str = "") -> str:
        """Kullanıcının gösterdiği GGUF; modelin id'sini döndürür. Bizim modellerimizden biriyse katalog modeli
        sayılır (download() doğrular), değilse yerel sohbet modeli olarak eklenir."""
        p = Path(path)
        size = p.stat().st_size if p.is_file() else 0
        m = next((m for m in catalog()["models"] if m["size"] == size), None) if p not in self.rejected else None
        if kind and kind != (m["kind"] if m else "chat"):
            names = {"chat": "sohbet", "embed": "arama"}
            raise ValueError(f"Bu dosya bir Kagan-Bilge {names[kind]} modeli değil.")
        if not m:
            return self.add_local(path)["id"]
        self._check_gguf(p)
        self.chosen[m["id"]] = p
        self.find()
        return m["id"]

    def delete(self, model_id: str) -> None:
        """Katalog modelinin dosyasını siler; uygulamanın klasörü dışındaki dosya kullanıcınındır, yalnızca kaydı silinir."""
        m = self.get(model_id)
        if self.jobs.running(f"model:{model_id}"):
            raise ValueError("Önce indirmeyi durdurun.")
        if m["local"]:
            rest = [x for x in self.settings["local_models"] if x["id"] != model_id]
            self.settings.update({"local_models": rest})
            return
        if m["external"]:
            rest = {k: v for k, v in self.settings["model_files"].items() if k != model_id}
            self.settings.update({"model_files": rest})
            self.jobs.jobs.pop(f"model:{model_id}", None)
            self.find()
            return
        Path(m["path"]).unlink(missing_ok=True)
        Path(m["path"] + ".part").unlink(missing_ok=True)
        self.jobs.jobs.pop(f"model:{model_id}", None)
        self.find()

    @staticmethod
    def _check_gguf(p: Path) -> None:
        if not p.is_file():
            raise ValueError("Dosya bulunamadı.")
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                raise ValueError("Bu bir GGUF dosyası değil.")

    def add_local(self, path: str) -> dict:
        p = Path(path)
        self._check_gguf(p)
        model_id = "yerel-" + hashlib.sha256(str(p.resolve()).lower().encode()).hexdigest()[:10]
        rest = [x for x in self.settings["local_models"] if x["id"] != model_id]
        self.settings.update({"local_models": [*rest, {"id": model_id, "path": str(p), "name": p.stem}]})
        return self.get(model_id)
