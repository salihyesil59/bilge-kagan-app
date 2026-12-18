"""Uygulamanın kendini güncellemesi: GitHub Releases'teki yeni kurulum dosyasını indirir, doğrular ve çalıştırır.

Yalnızca program dosyaları değişir; modeller, llama.cpp, sohbetler ve ayarlar veri klasöründe kalır. Geliştirme:
BILGE_KAGAN_RELEASES, sürüm bilgisinin alınacağı başka bir adrestir."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from bilge_kagan import __version__
from bilge_kagan.downloads import Job, Jobs, fetch
from bilge_kagan.paths import sub

REPO = "salihyesil59/bilge-kagan-app"
RELEASES = os.environ.get("BILGE_KAGAN_RELEASES") or f"https://api.github.com/repos/{REPO}/releases/latest"
SETUP = re.compile(r"BilgeKagan-Setup-[\d.]+\.exe")
# /SILENT ilerlemeyi gösterir, soru sormaz; /RESTARTAPP setup.iss'in kurulumdan sonra uygulamayı açmasını sağlar
ARGS = ["/SILENT", "/SP-", "/NORESTART", "/RESTARTAPP=1"]


def version(tag: str) -> tuple[int, ...]:
    """ "v1.10.0" → (1, 10, 0); sürüm numarası değilse ()."""
    m = re.fullmatch(r"v?(\d+(?:\.\d+)*)", tag.strip())
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def latest() -> dict | None:
    """Yayındaki en son sürüm; hiç sürüm yoksa None."""
    req = urllib.request.Request(RELEASES, headers={"User-Agent": f"BilgeKagan/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    asset = next((a for a in data["assets"] if SETUP.fullmatch(a["name"])), None)
    return {
        "version": data["tag_name"].removeprefix("v"),
        "page": data["html_url"],
        "notes": (data.get("body") or "").strip()[:2000],
        "setup": asset
        and {
            "name": asset["name"],
            "url": asset["browser_download_url"],
            "size": asset["size"],
            "sha256": (asset.get("digest") or "").removeprefix("sha256:"),
        },
    }


def run_setup(path: Path) -> None:
    # PyInstaller'ın kitaplık klasörü kurulum programına geçmesin: oradaki dosyalar değiştirilecek
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    subprocess.Popen([str(path), *ARGS], cwd=path.parent, close_fds=True)


class Updates:
    def __init__(self, jobs: Jobs):
        self.jobs = jobs
        self.folder = sub("updates")
        self.installed = bool(getattr(sys, "frozen", False))  # kaynak koddan çalışırken kurulum yapılmaz
        self.release: dict | None = None
        self.state = ""  # "" | checking | ready | error
        self.quit: Callable[[], None] = lambda: None  # app.py: pencereyi kapatıp uygulamadan çıkar

    def available(self) -> bool:
        return bool(self.release and version(self.release["version"]) > version(__version__))

    def info(self) -> dict:
        new = self.release if self.available() else None
        return {
            "state": self.state,
            "version": new["version"] if new else "",
            "page": new["page"] if new else "",
            "notes": new["notes"] if new else "",
            "size": new["setup"]["size"] if new and new["setup"] else 0,
            "installable": bool(self.installed and new and new["setup"] and new["setup"]["sha256"]),
        }

    def check(self) -> None:
        self.state = "checking"
        try:
            self.release = latest()
            self.state = "ready"
        except (OSError, ValueError, KeyError):  # internet yok ya da beklenmeyen yanıt
            self.state = "error"

    def start(self, automatic: bool) -> None:
        """Açılışta: önceki güncellemenin dosyalarını siler ve istenmişse yeni sürüme bakar."""
        for path in self.folder.glob("*.exe"):
            try:
                path.unlink()
            except OSError:  # kurulum programı henüz kapanmamış; sonraki açılışta silinir
                pass
        if automatic:
            threading.Thread(target=self.check, name="update-check", daemon=True).start()

    def install(self) -> Job:
        if not self.info()["installable"]:
            raise ValueError("Bu sürüm uygulama içinden kurulamıyor. Sürüm sayfasından indirin.")
        setup = self.release["setup"]

        def work(job: Job) -> None:
            job.step = "Yeni sürüm indiriliyor"
            path = fetch(
                setup["url"], self.folder / setup["name"], setup["sha256"], setup["size"], job.stop, job.progress
            )
            job.step = "Kuruluyor, uygulama yeniden açılacak"
            run_setup(path)
            self.quit()

        return self.jobs.start("app-update", setup["size"], work)
