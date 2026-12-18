"""Model listesi: katalogdaki Kagan-Bilge modelleri ve kullanıcının eklediği yerel GGUF dosyaları."""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import cache
from pathlib import Path

from bilge_kagan import __version__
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


def published(page: str) -> dict[str, dict]:
    """Hugging Face deposundaki dosyaların şimdiki sürümü: {dosya adı: {"size", "sha256", "url"}}."""
    url = page.replace("huggingface.co/", "huggingface.co/api/models/") + "?blobs=true"
    req = urllib.request.Request(url, headers={"User-Agent": f"BilgeKagan/{__version__}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
    return {
        s["rfilename"]: {
            "size": s["size"],
            "sha256": s["lfs"]["sha256"],
            "url": f"{page}/resolve/{data['sha']}/{s['rfilename']}",
        }
        for s in data["siblings"]
        if s.get("lfs") and re.fullmatch(r"[0-9a-f]{64}", s["lfs"]["sha256"])
    }


def is_gguf(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(4) == b"GGUF"


def from_own_repo(m: dict, path: Path) -> bool:
    """Dosya modelin kendi Hugging Face deposundan mı indirilmiş? Öyleyse katalogdakinden farklı bir sürüm olabilir."""
    repo = "models--" + "--".join(m["page"].split("/")[-2:])
    return path.name == m["file"] and path.parent.parent.parent.name == repo and is_gguf(path)


class Models:
    def __init__(self, settings: Settings, jobs: Jobs):
        self.settings, self.jobs = settings, jobs
        self.chosen: dict[str, Path] = {}  # kullanıcının gösterdiği, henüz doğrulanmamış katalog dosyaları
        self.rejected: set[Path] = set()  # özeti tutmayanlar
        self.found: dict[str, Path] = {}
        self.find()

    def find(self) -> None:
        """İndirilmemiş katalog modellerini Hugging Face klasöründe arar. Adı ve boyutu tutan dosya aday olur;
        özeti, kullanılmadan önce download() doğrular. Yoksa modelin kendi deposundan inmiş en yeni sürüm alınır."""
        found = {}
        for m in catalog()["models"]:
            if self.get(m["id"])["installed"]:
                continue
            paths = [self.chosen[m["id"]]] if m["id"] in self.chosen else []
            paths += self._hub_files(m)
            paths = [p for p in paths if p not in self.rejected and p.is_file()]
            same = [p for size, _ in self._known(m) for p in paths if p.stat().st_size == size]
            others = sorted((p for p in paths if from_own_repo(m, p)), key=lambda p: p.stat().st_mtime, reverse=True)
            if same or others:
                found[m["id"]] = (same or others)[0]
        self.found = found

    @staticmethod
    def _hub_files(m: dict) -> list[Path]:
        return [p for folder in hub_folders() for p in folder.glob(f"models--*/snapshots/*/{m['file']}")]

    def _latest(self, m: dict) -> dict | None:
        """Hugging Face'te en son görülen sürüm. Uygulama güncellenip katalog değiştiyse eski bilgi sayılmaz."""
        new = self.settings["model_latest"].get(m["id"])
        return new if new and new["base"] == m["sha256"] else None

    def _known(self, m: dict) -> list[tuple[int, str]]:
        """Katalog modelinin bilinen sürümleri (boyut, özet), yeniden eskiye."""
        new = self._latest(m)
        return [(v["size"], v["sha256"]) for v in (new, m) if v]

    def scan(self) -> int:
        """Bilgisayardaki modelleri yeniden arar; kullanılabilecek dosya sayısını döndürür."""
        self.rejected.clear()  # dosya bu arada değişmiş olabilir
        self.find()
        return len(self.found)

    def get(self, model_id: str) -> dict:
        """Modelin kaydı; "path" dosyanın yeri, "installed" yerinde olup olmadığı."""
        if m := builtin(model_id):
            path = self.settings.models_dir() / m["file"]
            other = self.settings["model_files"].get(model_id)
            external = bool(other) and not path.is_file() and Path(other).is_file()
            if external:
                path = Path(other)
            new, installed = self._latest(m), path.is_file()
            outdated = bool(new) and installed and self._version(m, path) != new["sha256"]
            m = {**m, **{k: new[k] for k in ("size", "sha256", "url")}} if new else m
            return {
                **m, "path": str(path), "installed": installed, "local": False, "external": external,
                "outdated": outdated,
            }  # fmt: skip
        for m in self.settings["local_models"]:
            if m["id"] == model_id:
                path = Path(m["path"])
                size = path.stat().st_size if path.is_file() else 0
                return {**m, "kind": "chat", "quant": "", "size": size, "installed": path.is_file(), "local": True}
        raise KeyError(model_id)

    def _version(self, m: dict, path: Path) -> str:
        """Kurulu dosyanın özeti; kaydı yoksa (eski sürümden kalan kurulum) boyutundan anlaşılır."""
        if have := self.settings["model_versions"].get(m["id"]):
            return have
        size = path.stat().st_size
        return next((sha for known, sha in reversed(self._known(m)) if known == size), "")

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
                self._record(m["id"], m["sha256"])
            job.progress(m["size"])

        return self.jobs.start(f"model:{model_id}", m["size"], work)

    def check(self) -> int:
        """Hugging Face'teki sürümlere bakar; güncellenebilecek kurulu model sayısını döndürür."""
        models = catalog()["models"]
        try:
            repos = {page: published(page) for page in {m["page"] for m in models}}
        except (OSError, ValueError, KeyError, TypeError) as e:  # internet yok ya da beklenmeyen yanıt
            raise ValueError("Hugging Face'e ulaşılamadı. İnternet bağlantınızı denetleyin.") from e
        latest = {
            m["id"]: {**repos[m["page"]][m["file"]], "base": m["sha256"]}
            for m in models
            if m["file"] in repos[m["page"]]
        }
        self.settings.update({"model_latest": latest})
        self.find()
        return len(self.outdated())

    def outdated(self) -> list[str]:
        return [m["id"] for m in self.all() if m.get("outdated")]

    def update(self, model_id: str, idle: Callable[[str], AbstractContextManager]) -> Job:
        """Kurulu modeli Hugging Face'teki sürümle değiştirir. Yeni dosya bilgisayardaysa o kullanılır, yoksa
        uygulamanın klasörüne indirilir; Hugging Face klasöründeki eski dosyaya dokunulmaz. idle(model_id), dosya
        değişirken modeli kapalı tutar."""
        m = self.get(model_id)
        if not m.get("outdated"):
            raise ValueError("Bu modelin yeni sürümü yok.")
        own = self.settings.models_dir() / m["file"]

        def work(job: Job) -> None:
            for path in self._hub_files(m):
                if str(path) != m["path"] and path.stat().st_size == m["size"]:
                    job.step = "Bilgisayardaki dosya doğrulanıyor"
                    if self._digest(path, job) == m["sha256"]:
                        with idle(model_id):
                            own.unlink(missing_ok=True)
                            self._record(model_id, m["sha256"], path)
                        return
            job.step = "Yeni sürüm indiriliyor"
            new = own.with_name(own.name + ".new")
            fetch(m["url"], new, m["sha256"], m["size"], job.stop, job.progress)
            with idle(model_id):
                os.replace(new, own)
                self._record(model_id, m["sha256"])

        return self.jobs.start(f"model:{model_id}", m["size"], work)

    def _adopt(self, m: dict, path: Path, job: Job) -> None:
        digest, size = self._digest(path, job), path.stat().st_size
        known = self._known(builtin(m["id"]) or m)
        # boyutu bilinmeyen dosya yalnızca modelin kendi deposundansa aday olur: başka bir sürüm
        if digest not in [sha for _, sha in known] and size in [n for n, _ in known]:
            self.rejected.add(path)
            self.chosen.pop(m["id"], None)
            self.find()
            raise DownloadError(f"{path} bozuk ya da farklı bir model. Yeniden deneyince model indirilecek.")
        self._record(m["id"], digest, path)
        self.find()

    @staticmethod
    def _digest(path: Path, job: Job) -> str:
        digest, done = hashlib.sha256(), 0
        with path.open("rb") as f:
            while block := f.read(BLOCK):
                if job.stop.is_set():
                    raise Paused
                digest.update(block)
                done += len(block)
                job.progress(done)
        return digest.hexdigest()

    def _record(self, model_id: str, sha256: str, path: Path | None = None) -> None:
        """Kurulu dosyanın sürümünü ve uygulamanın klasörü dışındaysa yerini kaydeder."""
        with self.settings.lock:  # aynı anda iki model inebilir
            files = {k: v for k, v in self.settings["model_files"].items() if k != model_id}
            changes = {"model_versions": {**self.settings["model_versions"], model_id: sha256}, "model_files": files}
            if path:
                files[model_id] = str(path)
                # aynı dosya önceden elle eklendiyse listede iki kez durmasın
                same = [x["id"] for x in self.settings["local_models"] if Path(x["path"]) == path]
                if same:
                    changes["local_models"] = [x for x in self.settings["local_models"] if x["id"] not in same]
                if self.settings["chat_model"] in same:
                    changes["chat_model"] = model_id
            self.settings.update(changes)

    def _forget(self, model_id: str) -> None:
        with self.settings.lock:
            self.settings.update(
                {
                    k: {i: v for i, v in self.settings[k].items() if i != model_id}
                    for k in ("model_files", "model_versions")
                }
            )
        self.jobs.jobs.pop(f"model:{model_id}", None)
        self.find()

    def choose(self, path: str, kind: str = "") -> str:
        """Kullanıcının gösterdiği GGUF; modelin id'sini döndürür. Bizim modellerimizden biriyse katalog modeli
        sayılır (download() doğrular), değilse yerel sohbet modeli olarak eklenir."""
        p = Path(path)
        size = p.stat().st_size if p.is_file() else 0
        known = catalog()["models"] if size and p not in self.rejected else []
        m = next((m for m in known if size in [n for n, _ in self._known(m)] or from_own_repo(m, p)), None)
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
            self._forget(model_id)
            return
        for end in ("", ".part", ".new", ".new.part"):
            Path(m["path"] + end).unlink(missing_ok=True)
        self._forget(model_id)

    @staticmethod
    def _check_gguf(p: Path) -> None:
        if not p.is_file():
            raise ValueError("Dosya bulunamadı.")
        if not is_gguf(p):
            raise ValueError("Bu bir GGUF dosyası değil.")

    def add_local(self, path: str) -> dict:
        p = Path(path)
        self._check_gguf(p)
        model_id = "yerel-" + hashlib.sha256(str(p.resolve()).lower().encode()).hexdigest()[:10]
        rest = [x for x in self.settings["local_models"] if x["id"] != model_id]
        self.settings.update({"local_models": [*rest, {"id": model_id, "path": str(p), "name": p.stem}]})
        return self.get(model_id)
