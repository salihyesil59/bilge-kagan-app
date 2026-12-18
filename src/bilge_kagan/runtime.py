"""llama.cpp kurulumları: <veri>/llama/<sürüm>-<backend>/. Yeni sürüm eskisinin yanına kurulur, denenir ve ancak
çalışırsa etkin olur; önceki sürüm geri dönmek için kalır.

Geliştirme: BILGE_KAGAN_LLAMA, kurulum yapmadan kullanılacak bir llama.cpp klasörüdür (CUDA kitaplıkları dahil)."""

from __future__ import annotations

import json
import os
import re
import shutil
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

from bilge_kagan import __version__
from bilge_kagan.downloads import Job, Jobs, fetch
from bilge_kagan.models import catalog
from bilge_kagan.paths import sub
from bilge_kagan.settings import Settings

LATEST = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=1"
PATTERNS = {
    "cuda-13": r"win-cuda-13\.\d+-x64",
    "cuda-12": r"win-cuda-12\.\d+-x64",
    "vulkan": r"win-vulkan-x64",
    "rocm": r"win-rocm-[\d.]+-x64",
    "cpu": r"win-cpu-x64",
}
NAMES = {"cuda-13": "CUDA 13", "cuda-12": "CUDA 12", "vulkan": "Vulkan", "rocm": "ROCm", "cpu": "CPU"}
EXE = "llama-server.exe"
EXTERNAL = os.environ.get("BILGE_KAGAN_LLAMA", "")
CUDA_DLL = "cublas64_*.dll"


def latest_release() -> dict:
    req = urllib.request.Request(LATEST, headers={"User-Agent": f"BilgeKagan/{__version__}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())[0]
    assets = [
        {
            "name": a["name"],
            "url": a["browser_download_url"],
            "size": a["size"],
            "sha256": (a.get("digest") or "").removeprefix("sha256:"),
        }
        for a in data["assets"]
    ]
    return {"tag": data["tag_name"], "assets": assets}


def pick(release: dict, backend: str) -> tuple[dict, dict | None]:
    """Sürümün bu backend için zip'i ve (CUDA'da) cudart zip'i."""
    pattern = PATTERNS[backend]
    main = next((a for a in release["assets"] if re.fullmatch(rf"llama-.+-bin-{pattern}\.zip", a["name"])), None)
    if not main:
        raise ValueError(f"llama.cpp {release['tag']} sürümünde {NAMES[backend]} paketi yok.")
    cudart = None
    if backend.startswith("cuda"):
        version = re.search(r"win-cuda-[\d.]+-x64", main["name"]).group()
        cudart = next((a for a in release["assets"] if a["name"] == f"cudart-llama-bin-{version}.zip"), None)
        if not cudart:
            raise ValueError(f"llama.cpp {release['tag']} sürümünde CUDA kitaplıkları yok.")
    for a in (main, cudart):
        if a and not a["sha256"]:
            raise ValueError(f"{a['name']} için SHA-256 özeti yayınlanmamış; güvenli kurulamıyor.")
    return main, cudart


def unpack(archive: Path, dest: Path) -> None:
    """Önce geçici klasöre açar, sonra yerine taşır: yarım kalan kurulum tam sanılmaz."""
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(archive) as z:
        z.extractall(tmp)
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(tmp, dest)


def find(folder: Path, name: str) -> Path | None:
    return next(folder.rglob(name), None) if folder.is_dir() else None


class Runtime:
    def __init__(self, settings: Settings, jobs: Jobs):
        self.settings, self.jobs = settings, jobs
        self.root = sub("llama")

    def installed(self) -> list[dict]:
        out = []
        if EXTERNAL:
            ok = find(Path(EXTERNAL), EXE) is not None
            out.append(
                {
                    "id": "external",
                    "tag": Path(EXTERNAL).name,
                    "backend": "",
                    "name": "BILGE_KAGAN_LLAMA",
                    "cudart": "",
                    "ok": ok,
                }
            )
        for path in sorted(self.root.glob("*/install.json")):
            info = json.loads(path.read_text(encoding="utf-8"))
            ok = find(path.parent, EXE) is not None
            if info["cudart"]:
                ok = ok and find(self.root / info["cudart"], CUDA_DLL) is not None
            out.append({**info, "id": path.parent.name, "ok": ok})
        return out

    def active(self) -> dict | None:
        """Etkin kurulum; dosyaları kaybolduysa ok=False (arayüz "Onar" sunar)."""
        wanted = "external" if EXTERNAL else self.settings["runtime"]
        return next((r for r in self.installed() if r["id"] == wanted), None)

    def command(self, runtime_id: str | None = None) -> tuple[Path, dict[str, str]]:
        """llama-server'ın yolu ve ortamı (cudart klasörü PATH'te)."""
        if EXTERNAL and not runtime_id:
            folder = Path(EXTERNAL)
        else:
            folder = self.root / (runtime_id or self.settings["runtime"] or "yok")
        exe = find(folder, EXE)
        if not exe and not (EXTERNAL or runtime_id or self.settings["runtime"]):  # kurulum atlandı
            raise FileNotFoundError("llama.cpp kurulu değil. Ayarlar sayfasındaki llama.cpp bölümünden kurun.")
        if not exe:
            raise FileNotFoundError("llama.cpp dosyaları eksik. Ayarlar sayfasındaki llama.cpp bölümünden onarın.")
        env = dict(os.environ)
        if folder == Path(EXTERNAL):
            return exe, env
        info = json.loads((folder / "install.json").read_text(encoding="utf-8"))
        if info["cudart"]:
            dll = find(self.root / info["cudart"], CUDA_DLL)
            if not dll:
                raise FileNotFoundError("CUDA kitaplıkları bulunamadı. Ayarlar > llama.cpp bölümünden onarın.")
            env["PATH"] = f"{dll.parent}{os.pathsep}{env.get('PATH', '')}"
        return exe, env

    def download_size(self, backend: str) -> int:
        """Test edilmiş sürümün bu backend için indirilecek boyutu (kurulu olanlar sayılmaz)."""
        return sum(a["size"] for a, _ in self._missing(catalog()["runtime"], backend)[0])

    def _missing(self, release: dict, backend: str) -> tuple[list[tuple[dict, Path]], Path, str]:
        main, cudart = pick(release, backend)
        folder = self.root / f"{release['tag']}-{backend}"
        # cudart sürümler arasında çoğunlukla aynıdır (aynı özet): bir kez indirilir
        cudart_id = f"cudart-{cudart['sha256'][:12]}" if cudart else ""
        wanted = []
        if cudart and not find(self.root / cudart_id, CUDA_DLL):
            wanted.append((cudart, self.root / cudart_id))
        if not find(folder, EXE):
            wanted.append((main, folder))
        return wanted, folder, cudart_id

    def install(self, backend: str, latest: bool = False, check: Callable[[str], None] | None = None) -> Job:
        """Kurar ve etkinleştirir. check(runtime_id) yeni sürümü dener; hata verirse eski sürüm etkin kalır."""

        def work(job: Job) -> None:
            job.step = "Sürüm bilgisi alınıyor"
            release = latest_release() if latest else catalog()["runtime"]
            wanted, folder, cudart_id = self._missing(release, backend)
            job.total = sum(a["size"] for a, _ in wanted)
            before = 0
            for asset, dest in wanted:
                job.step = "llama.cpp indiriliyor"
                archive = self.root / asset["name"]

                def report(n: int, base: int = before) -> None:
                    job.progress(base + n)

                fetch(asset["url"], archive, asset["sha256"], asset["size"], job.stop, report)
                before += asset["size"]
                job.step = "Kuruluyor"
                unpack(archive, dest)
                archive.unlink()
            info = {"tag": release["tag"], "backend": backend, "name": NAMES[backend], "cudart": cudart_id}
            (folder / "install.json").write_text(json.dumps(info), encoding="utf-8")
            if check:
                job.step = "Deneniyor"
                try:
                    check(folder.name)
                except Exception as e:
                    raise RuntimeError(f"Yeni sürüm çalışmadı, önceki sürümde kalındı: {e}") from e
            self.activate(folder.name)
            job.progress(job.total)

        return self.jobs.start("runtime", 0, work)

    def activate(self, runtime_id: str) -> None:
        if not any(r["id"] == runtime_id and r["ok"] for r in self.installed()):
            raise ValueError("Bu sürüm kurulu değil.")
        current = self.settings["runtime"]
        if current != runtime_id:
            self.settings.update({"runtime": runtime_id, "runtime_previous": current})
        self._clean()

    def _clean(self) -> None:
        """Etkin ve önceki dışındaki sürümleri ve artık kullanılmayan cudart klasörlerini siler."""
        keep = {self.settings["runtime"], self.settings["runtime_previous"]}
        for r in self.installed():
            if r["id"] in keep:
                keep.add(r["cudart"])
        for folder in self.root.iterdir():
            if folder.is_dir() and folder.name not in keep:
                shutil.rmtree(folder, ignore_errors=True)
