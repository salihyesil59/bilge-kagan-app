"""Donanım tespiti ve "Otomatik" ayarların seçimi."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import winreg
from dataclasses import asdict, dataclass, field

from bilge_kagan.models import builtin

MIB = 1024**2
NO_WINDOW = 0x08000000
CHAT = "Kagan-Bilge-9B-"
EMBED = "Kagan-Bilge-embedding-1B-"
KV_BYTES = {"f16": 2.0, "q8_0": 34 / 32, "q4_0": 18 / 32}  # değer başına bayt
OVERHEAD = 300  # MiB: hesap tamponları
DESKTOP = 1000  # MiB: Windows masaüstüne ve diğer uygulamalara bırakılan bellek
EMBED_VRAM = 1700  # MiB: Q8_0 ağırlıklar + tamponlar
# Büyükten küçüğe denenir; tahmini belleği sığan ilk seçenek alınır.
TIERS = [("Q8_0", 40960), ("Q4_K_M", 32768), ("IQ4_XS", 24576), ("IQ3_XXS", 16384)]


@dataclass
class Gpu:
    name: str
    vendor: str  # nvidia | amd | intel | other
    vram: int  # MiB
    cuda: str = ""  # sürücünün desteklediği CUDA sürümü


@dataclass
class Hardware:
    cpu: str
    cores: int  # fiziksel çekirdek
    ram: int  # MiB
    gpus: list[Gpu] = field(default_factory=list)

    @property
    def gpu(self) -> Gpu | None:
        """Modelin çalışacağı kart: en çok belleği olan; tümleşik grafikler (4 GB altı) sayılmaz."""
        usable = [g for g in self.gpus if g.vram >= 3900]
        return max(usable, key=lambda g: g.vram, default=None)

    def info(self) -> dict:
        return {**asdict(self), "gpu": asdict(self.gpu) if self.gpu else None}


def _nvidia() -> list[Gpu]:
    exe = shutil.which("nvidia-smi") or os.path.expandvars(r"%SystemRoot%\System32\nvidia-smi.exe")

    def run(*args: str) -> str:
        return subprocess.run(
            [exe, *args], capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW, check=True
        ).stdout

    try:
        rows = run("--query-gpu=name,memory.total", "--format=csv,noheader,nounits").strip().splitlines()
        m = re.search(r"CUDA (?:UMD )?Version:\s*(\d+\.\d+)", run())
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for row in rows:
        name, _, vram = row.rpartition(",")
        if vram.strip().isdigit():
            out.append(Gpu(name.strip(), "nvidia", int(vram), m.group(1) if m else ""))
    return out


def _registry_gpus() -> list[Gpu]:
    """NVIDIA dışındaki kartlar: bellek, ekran bağdaştırıcısının kayıt defteri anahtarında 64 bit olarak durur."""
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    out = []
    for i in range(32):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"{base}\{i:04d}") as key:
                name = winreg.QueryValueEx(key, "DriverDesc")[0]
                vram = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]
        except OSError:
            continue
        low = name.lower()
        vendor = "other"
        for hint, v in (("nvidia", "nvidia"), ("amd", "amd"), ("radeon", "amd"), ("intel", "intel")):
            if hint in low:
                vendor = v
                break
        if isinstance(vram, int):
            out.append(Gpu(name, vendor, vram // MIB))
    return out


def _ram() -> int:
    class Status(ctypes.Structure):
        _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "avail", "page", "apage", "virt", "avirt", "ext")
        ]

    s = Status()
    s.size = ctypes.sizeof(s)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s))
    return s.total // MIB


def _cores() -> int:
    """Fiziksel çekirdek sayısı (RelationProcessorCore kayıtları)."""
    size = ctypes.c_ulong(0)
    call = ctypes.windll.kernel32.GetLogicalProcessorInformationEx
    call(0, None, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value)
    if not call(0, buf, ctypes.byref(size)):
        return max(1, (os.cpu_count() or 2) // 2)
    count = at = 0
    while at < size.value:
        count += 1
        at += int.from_bytes(buf.raw[at + 4 : at + 8], "little")
    return max(1, count)


def detect() -> Hardware:
    nvidia = _nvidia()
    others = [g for g in _registry_gpus() if not (nvidia and g.vendor == "nvidia")]
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
    return Hardware(cpu, _cores(), _ram(), nvidia + others)


def kv_mib(model: dict, ctx: int, kv: str) -> int:
    """KV önbelleğinin boyutu; yerel modellerin mimarisi bilinmediğinden onlar için 0."""
    if "layers" not in model:
        return 0
    values = model["layers"] * model["kv_heads"] * model["head_dim"] * 2
    return int(ctx * values * KV_BYTES[kv] / MIB)


def vram_mib(model: dict, ctx: int, kv: str) -> int:
    return model["size"] // MIB + kv_mib(model, ctx, kv) + OVERHEAD


def backend_for(hw: Hardware, wanted: str = "auto") -> str:
    """llama.cpp derlemesi: cuda-13 | cuda-12 | vulkan | rocm | cpu. CUDA 13 eski kartları (Pascal ve öncesi)
    bırakmıştır; onların sürücüsü 13.5 bildirmediği için 12.4 seçilir."""
    gpu = hw.gpu
    if wanted == "cuda" or (wanted == "auto" and gpu and gpu.vendor == "nvidia"):
        version = tuple(int(x) for x in (gpu.cuda if gpu and gpu.cuda else "0.0").split("."))
        if version >= (13, 5):
            return "cuda-13"
        if version >= (12, 4) or wanted == "cuda":
            return "cuda-12"
    if wanted == "auto":
        return "vulkan" if gpu else "cpu"
    return wanted


def resolve(hw: Hardware, settings, model: dict | None = None) -> dict:
    """Ayarlardaki "auto" değerlerin yerine donanıma uygun olanlar. model: seçili yerel GGUF'un kaydı."""
    backend = backend_for(hw, settings["backend"])
    vram = hw.gpu.vram if hw.gpu and backend != "cpu" else 0
    room = vram - DESKTOP
    kv = settings["kv_type"] if settings["kv_type"] != "auto" else "q8_0"
    model_id = settings["chat_model"]
    if model_id == "auto":
        quant = next((q for q, c in TIERS if vram_mib(builtin(CHAT + q), c, kv) <= room), None)
        # hiçbiri tam sığmıyor: kısmen GPU'da ya da yalnızca CPU'da
        model_id = CHAT + (quant or ("IQ4_XS" if hw.ram >= 15000 else "IQ3_XXS"))
    model = builtin(model_id) or model or {"size": 0}
    if settings["ctx"] != "auto":
        ctx = min(settings["ctx"], model.get("max_ctx", settings["ctx"]))
    else:
        sizes = (40960, 32768, 24576, 16384) if "layers" in model else ()
        ctx = next((c for c in sizes if vram_mib(model, c, kv) <= room), 8192)
    used = vram_mib(model, ctx, kv) if vram else 0
    device = settings["embed_device"]
    if device == "auto":
        device = "gpu" if vram and used + EMBED_VRAM <= room else "cpu"
    elif device == "gpu" and not vram:
        device = "cpu"

    def pick(key: str, auto):
        return settings[key] if settings[key] != "auto" else auto

    return {
        "backend": backend,
        "chat_model": model_id,
        "embed_model": pick("embed_model", EMBED + "Q8_0"),
        "ctx": ctx,
        "kv_type": kv,
        "gpu_layers": settings["gpu_layers"] if vram else 0,  # auto: llama.cpp sığan kadar katmanı koyar
        "flash_attn": pick("flash_attn", "on"),
        "threads": pick("threads", hw.cores),
        "embed_device": device,
        # ikisi birden sığmıyor: çok belge birikince sohbet modeli yerini bir süre arama modeline bırakır
        "embed_bulk": settings["embed_device"] == "auto" and device == "cpu" and bool(vram),
        "embed_threads": pick("embed_threads", max(1, hw.cores - 2)),
        "vram_used": used + (EMBED_VRAM if device == "gpu" else 0),
        "vram_total": vram,
        "fits": "layers" in model and bool(vram) and used <= room,
    }
