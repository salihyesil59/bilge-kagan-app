"""İndirmeler: kaldığı yerden sürer, duraklatılabilir ve dosya ancak SHA-256 özeti tutarsa yerine konur."""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from bilge_kagan import __version__

BLOCK = 1024 * 1024
RETRIES = 5
SPARE_DISK = 1024**3  # indirme bitince diskte en az bu kadar yer kalmalı


class DownloadError(Exception):
    """Kullanıcıya gösterilecek indirme hatası."""


class Paused(Exception):
    """Kullanıcı durdurdu; .part dosyası kalır."""


def fetch(
    url: str,
    dest: Path,
    sha256: str,
    size: int,
    stop: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
) -> Path:
    """url'yi dest'e indirir. size yaklaşık olabilir; doğruluğu özet belirler."""
    stop = stop or threading.Event()
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    done = 0
    if part.is_file():
        with part.open("rb") as f:
            while block := f.read(BLOCK):
                if stop.is_set():
                    raise Paused
                digest.update(block)
                done += len(block)
                if progress:
                    progress(done)
    if shutil.disk_usage(dest.parent).free < size - done + SPARE_DISK:
        need = (size - done + SPARE_DISK) / 1024**3
        raise DownloadError(f"Diskte yeterli yer yok: yaklaşık {need:.1f} GB boş alan gerekiyor.")

    failures = 0
    while True:
        before = done
        try:
            headers = {"User-Agent": f"BilgeKagan/{__version__}"}
            if done:
                headers["Range"] = f"bytes={done}-"
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                if done and r.status != 206:  # sunucu kaldığı yerden sürdürmüyor: baştan
                    digest, done = hashlib.sha256(), 0
                expected = done + int(r.headers.get("Content-Length") or 0)
                with part.open("ab" if done else "wb") as f:
                    while block := r.read(BLOCK):
                        f.write(block)
                        digest.update(block)
                        done += len(block)
                        if progress:
                            progress(done)
                        if stop.is_set():
                            raise Paused
            if done < expected:
                raise ConnectionError("bağlantı erken kapandı")
            break
        except urllib.error.HTTPError as e:
            if e.code == 416:  # .part zaten tam; özet karar verir
                break
            if e.code < 500 and e.code != 429:
                raise DownloadError(f"Sunucu indirmeyi reddetti (HTTP {e.code}).") from e
            error: Exception = e
        except OSError as e:
            error = e
        failures = 1 if done > before else failures + 1
        if failures >= RETRIES:
            raise DownloadError(f"İndirme kesildi: {error}. İnternet bağlantınızı denetleyip sürdürün.") from error
        if stop.wait(min(2**failures, 20)):
            raise Paused
    if digest.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise DownloadError("İndirilen dosya bozuk (SHA-256 özeti tutmuyor). Yeniden deneyin.")
    os.replace(part, dest)
    return dest


class Job:
    """Arka planda çalışan, ilerlemesi izlenen bir iş (model indirme, llama.cpp kurma)."""

    def __init__(self, key: str, total: int, work: Callable[[Job], None]):
        self.key, self.total, self.work = key, total, work
        self.done = 0
        self.state = "running"  # running | paused | done | error
        self.step = ""
        self.error = ""
        self.stop = threading.Event()
        self._started: float = time.monotonic()
        self._base: int | None = None
        self.thread = threading.Thread(target=self._run, name=f"job-{key}", daemon=True)

    def _run(self) -> None:
        try:
            self.work(self)
            self.state = "done"
        except Paused:
            self.state = "paused"
        except Exception as e:  # iş parçacığının hatası arayüzde gösterilir
            self.error = str(e) or type(e).__name__
            self.state = "error"

    def progress(self, done: int) -> None:
        if self._base is None:
            self._started, self._base = time.monotonic(), done
        self.done = done

    def info(self) -> dict:
        seconds = time.monotonic() - self._started
        speed = (self.done - (self._base or 0)) / seconds if seconds > 1 and self.state == "running" else 0
        return {
            "key": self.key,
            "state": self.state,
            "step": self.step,
            "error": self.error,
            "done": self.done,
            "total": self.total,
            "speed": max(0, int(speed)),
        }


class Jobs:
    """Anahtar başına en çok bir çalışan iş."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()

    def start(self, key: str, total: int, work: Callable[[Job], None]) -> Job:
        with self.lock:
            job = self.jobs.get(key)
            if job and job.thread.is_alive():
                return job
            job = self.jobs[key] = Job(key, total, work)
            job.thread.start()
            return job

    def pause(self, key: str) -> None:
        if job := self.jobs.get(key):
            job.stop.set()

    def running(self, key: str) -> bool:
        job = self.jobs.get(key)
        return bool(job and job.thread.is_alive())

    def info(self) -> list[dict]:
        return [j.info() for j in list(self.jobs.values())]

    def stop_all(self) -> None:
        for job in list(self.jobs.values()):
            job.stop.set()
