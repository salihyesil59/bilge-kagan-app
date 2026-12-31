"""llama-server süreçleri. Hepsi bir Windows Job Object'e bağlanır: uygulama çökse de arkada süreç kalmaz."""

from __future__ import annotations

import ctypes
import json
import re
import secrets
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path

from bilge_kagan.hardware import NO_WINDOW
from bilge_kagan.paths import sub

START_TIMEOUT = 300  # saniye: yavaş diskten ilk yükleme uzun sürebilir
MEMORY_ERROR = re.compile(
    r"out of memory|failed to allocate|unable to allocate|ErrorOutOfDeviceMemory|failed to create context", re.I
)


class ServerError(Exception):
    def __init__(self, message: str, memory: bool = False):
        super().__init__(message)
        self.memory = memory


class _Basic(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64),
        ("job_time", ctypes.c_int64),
        ("flags", wintypes.DWORD),
        ("min_set", ctypes.c_size_t),
        ("max_set", ctypes.c_size_t),
        ("active", wintypes.DWORD),
        ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD),
        ("scheduling", wintypes.DWORD),
    ]


class _Extended(ctypes.Structure):
    _fields_ = [("basic", _Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel.CreateJobObjectW.restype = wintypes.HANDLE
_kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
_job: int | None = None


def _attach(proc: subprocess.Popen) -> None:
    """Süreci, uygulama kapanınca (nasıl kapanırsa kapansın) Windows'un sonlandıracağı işe ekler."""
    global _job
    if _job is None:
        job = _kernel.CreateJobObjectW(None, None)
        info = _Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not _kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        _job = job
    if not _kernel.AssignProcessToJobObject(_job, int(proc._handle)):
        raise ctypes.WinError(ctypes.get_last_error())


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """Bir llama-server. start, sunucu hazır olana kadar bekler."""

    prefill = True  # son mesaj asistanınsa cevap onun devamı olarak yazılır

    def __init__(self, name: str):
        self.name = name
        self.key = secrets.token_urlsafe(24)
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.state = "stopped"  # stopped | starting | ready | error
        self.error = ""
        self.log = sub("logs") / f"{name}.log"
        self.lock = threading.RLock()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def crashed(self) -> bool:
        """Hazırken kendiliğinden kapandıysa durumu hataya çevirir. stop() önce proc'u bıraktığı için karışmaz."""
        proc = self.proc
        if self.state != "ready" or proc is None or proc.poll() is None:
            return False
        self.state, self.error = "error", "Model sunucusu beklenmedik biçimde kapandı."
        return True

    def start(self, exe: Path, env: dict[str, str], args: list[str]) -> None:
        with self.lock:
            self.stop()
            self.state, self.error = "starting", ""
            self.port = free_port()
            command = [str(exe), "--host", "127.0.0.1", "--port", str(self.port), *args]
            try:
                with self.log.open("wb") as log:
                    self.proc = subprocess.Popen(
                        command,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        cwd=exe.parent,
                        env={**env, "LLAMA_API_KEY": self.key},
                        creationflags=NO_WINDOW,
                    )
                _attach(self.proc)
                self._wait(self.proc)
                self.state = "ready"
            except (OSError, ServerError) as e:
                self.stop()
                self.state, self.error = "error", str(e)
                raise

    def _wait(self, proc: subprocess.Popen) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                text = self.log_tail(200)
                if MEMORY_ERROR.search(text):
                    raise ServerError("Model belleğe sığmadı.", memory=True)
                lines = [x for x in text.splitlines() if re.search(r"error|failed|invalid", x, re.I)]
                detail = lines[-1].strip() if lines else f"çıkış kodu {proc.returncode}"
                raise ServerError(f"Model sunucusu açılamadı: {detail}")
            try:
                with urllib.request.urlopen(f"{self.url}/health", timeout=2) as r:
                    if r.status == 200:
                        return
            except OSError:  # henüz dinlemiyor ya da model yükleniyor (503)
                pass
            time.sleep(0.2)
        raise ServerError("Model sunucusu zamanında yanıt vermedi.")

    def stop(self) -> None:
        """Kilit beklemeden sonlandırır: yükleme sürerken de durdurulabilsin."""
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait(10)
        self.state = "stopped"

    def log_tail(self, lines: int = 60) -> str:
        if not self.log.is_file():
            return ""
        return "\n".join(self.log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])

    def post(self, path: str, body: dict, timeout: float = 600):
        """Açık HTTP yanıtı; akış için satır satır okunabilir."""
        req = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        return urllib.request.urlopen(req, timeout=timeout)


def chat_args(model: str, cfg: dict, ctx: int) -> list[str]:
    args = ["-m", model, "--jinja", "-c", str(ctx), "-np", "1", "-ctk", cfg["kv_type"], "-ctv", cfg["kv_type"]]
    args += ["-fa", cfg["flash_attn"], "-t", str(cfg["threads"]), "--reasoning-format", "deepseek"]
    if cfg["gpu_layers"] != "auto":
        args += ["-ngl", str(cfg["gpu_layers"])]
    elif cfg["fits"]:  # hesaba göre tamamı sığıyor; sığmazsa hata alıp bağlamı küçültürüz
        args += ["-ngl", "999", "--fit", "off"]
    return args


def embed_args(model: str, cfg: dict) -> list[str]:
    gpu = cfg["embed_device"] == "gpu"
    args = ["-m", model, "--embedding", "-c", "8192", "-b", "4096", "-ub", "4096", "-np", "4"]
    args += ["-ngl", "999" if gpu else "0", "-t", str(cfg["embed_threads"])]
    return args if gpu else [*args, "--device", "none"]


def start_chat(server: Server, exe: Path, env: dict[str, str], model: str, cfg: dict) -> int:
    """Sohbet modelini açar; belleğe sığmazsa bağlamı küçültüp yeniden dener. Kullanılan bağlamı döndürür."""
    ctx = cfg["ctx"]
    while True:
        try:
            server.start(exe, env, chat_args(model, cfg, ctx))
            return ctx
        except ServerError as e:
            if not e.memory or ctx <= 4096:
                raise
            ctx = max(4096, ctx * 2 // 3 // 1024 * 1024)
