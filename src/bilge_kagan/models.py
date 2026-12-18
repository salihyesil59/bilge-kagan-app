"""Model listesi: katalogdaki Kagan-Bilge modelleri ve kullanıcının eklediği yerel GGUF dosyaları."""

from __future__ import annotations

import hashlib
import json
from functools import cache
from pathlib import Path

from bilge_kagan.downloads import Job, Jobs, fetch
from bilge_kagan.paths import PACKAGE
from bilge_kagan.settings import Settings


@cache
def catalog() -> dict:
    return json.loads((PACKAGE / "catalog.json").read_text(encoding="utf-8"))


def builtin(model_id: str) -> dict | None:
    return next((m for m in catalog()["models"] if m["id"] == model_id), None)


class Models:
    def __init__(self, settings: Settings, jobs: Jobs):
        self.settings, self.jobs = settings, jobs

    def get(self, model_id: str) -> dict:
        """Modelin kaydı; "path" dosyanın yeri, "installed" yerinde olup olmadığı."""
        if m := builtin(model_id):
            path = self.settings.models_dir() / m["file"]
            return {**m, "path": str(path), "installed": path.is_file(), "local": False}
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
            out.append(m)
        return out

    def download(self, model_id: str) -> Job:
        m = self.get(model_id)
        if m["local"]:
            raise ValueError("Yerel model indirilmez.")

        def work(job: Job) -> None:
            job.step = "İndiriliyor"
            if not m["installed"]:
                fetch(m["url"], Path(m["path"]), m["sha256"], m["size"], job.stop, job.progress)
            job.progress(m["size"])

        return self.jobs.start(f"model:{model_id}", m["size"], work)

    def delete(self, model_id: str) -> None:
        """Katalog modelinin dosyasını siler; yerel modelin yalnızca kaydını (dosya kullanıcınındır)."""
        m = self.get(model_id)
        if self.jobs.running(f"model:{model_id}"):
            raise ValueError("Önce indirmeyi durdurun.")
        if m["local"]:
            rest = [x for x in self.settings["local_models"] if x["id"] != model_id]
            self.settings.update({"local_models": rest})
            return
        Path(m["path"]).unlink(missing_ok=True)
        Path(m["path"] + ".part").unlink(missing_ok=True)
        self.jobs.jobs.pop(f"model:{model_id}", None)

    def add_local(self, path: str) -> dict:
        p = Path(path)
        if not p.is_file():
            raise ValueError("Dosya bulunamadı.")
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                raise ValueError("Bu bir GGUF dosyası değil.")
        model_id = "yerel-" + hashlib.sha256(str(p.resolve()).lower().encode()).hexdigest()[:10]
        rest = [x for x in self.settings["local_models"] if x["id"] != model_id]
        self.settings.update({"local_models": [*rest, {"id": model_id, "path": str(p), "name": p.stem}]})
        return self.get(model_id)
