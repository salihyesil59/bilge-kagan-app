"""Kullanıcı ayarları (settings.json). "auto" değeri, hardware.resolve'un donanıma göre seçtiği değer demektir."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from bilge_kagan.paths import home

DEFAULTS: dict = {
    "setup_done": False,
    "models_dir": "",  # boş: <veri klasörü>/models
    "library_dir": "",  # boş: ~/local-library
    # sohbet modeli
    "chat_model": "auto",  # auto | katalogdaki id | yerel GGUF'un id'si
    "ctx": "auto",
    "kv_type": "auto",  # auto | f16 | q8_0 | q4_0
    "gpu_layers": "auto",
    "flash_attn": "auto",  # auto | on | off
    "threads": "auto",
    "temperature": 0.8,
    "top_p": 0.95,
    "presence_penalty": 1.0,
    "repeat_penalty": 1.0,  # 1.0 kalmalı: ceza </think> etiketini bastırır
    "max_tokens": 8192,
    # dış sunucu: açıksa sohbet modeli yerine kullanılır. API anahtarı burada durmaz (bkz. remote.py)
    "remote_on": False,
    "remote_url": "",
    "remote_model": "",  # boş: sunucunun ilk modeli
    "remote_ctx": "auto",
    # embedding modeli
    "embed_model": "auto",
    "embed_device": "auto",  # auto | cpu | gpu | off
    "embed_threads": "auto",
    # llama.cpp
    "backend": "auto",  # auto | cuda | vulkan | rocm | cpu
    "runtime": "",  # etkin kurulumun klasör adı
    "runtime_previous": "",
    # sohbet
    "library_mode": "auto",  # auto | on | off
    "web_mode": "auto",
    "ocr": "on",  # taranmış PDF'lerin metni arka planda tanınsın: on | off
    "instructions": "",  # kullanıcının kalıcı notu; sistem mesajına eklenir
    "theme": "system",  # system | light | dark
    "text_size": "normal",  # small | normal | large | huge
    "check_updates": "on",  # açılışta uygulamanın yeni sürümüne bak: on | off
    "model_updates": "notify",  # açılışta Hugging Face'e bak: notify (haber ver) | install (kendiliğinden kur) | off
    "local_models": [],  # [{"id", "path", "name"}]
    "model_files": {},  # katalog modelinin bilgisayarda bulunan, özeti doğrulanmış dosyası: {id: yol}
    "model_versions": {},  # kurulu katalog modellerinin SHA-256 özeti
    "model_latest": {},  # Hugging Face'te en son görülen sürümler: {id: {"size", "sha256", "url", "base"}}
}

MAX_INSTRUCTIONS = 2000  # karakter: her mesajda bağlamdan yer kaplar
CHOICES = {
    "kv_type": {"auto", "f16", "q8_0", "q4_0"},
    "flash_attn": {"auto", "on", "off"},
    "embed_device": {"auto", "cpu", "gpu", "off"},
    "backend": {"auto", "cuda", "vulkan", "rocm", "cpu"},
    "library_mode": {"auto", "on", "off"},
    "web_mode": {"auto", "on", "off"},
    "ocr": {"on", "off"},
    "theme": {"system", "light", "dark"},
    "text_size": {"small", "normal", "large", "huge"},
    "check_updates": {"on", "off"},
    "model_updates": {"notify", "install", "off"},
}
INTS = {
    "ctx": (2048, 131072), "remote_ctx": (2048, 1048576), "gpu_layers": (0, 999), "threads": (1, 256), "embed_threads": (1, 256),
}  # fmt: skip
FLOATS = {
    "temperature": (0.0, 2.0),
    "top_p": (0.05, 1.0),
    "presence_penalty": (0.0, 2.0),
    "repeat_penalty": (1.0, 2.0),
}


def validate(key: str, value):
    """Değerin denetlenmiş hâli; geçersizse ValueError."""
    if key not in DEFAULTS:
        raise ValueError(f"bilinmeyen ayar: {key}")
    if key in CHOICES:
        if value not in CHOICES[key]:
            raise ValueError(f"{key}: geçersiz değer {value!r}")
        return value
    if key in INTS:
        if value == "auto":
            return value
        low, high = INTS[key]
        if not low <= int(value) <= high:
            raise ValueError(f"{key}: {low} ile {high} arasında olmalı")
        return int(value)
    if key in FLOATS:
        low, high = FLOATS[key]
        if not low <= float(value) <= high:
            raise ValueError(f"{key}: {low} ile {high} arasında olmalı")
        return float(value)
    if key == "instructions":
        if not isinstance(value, str) or len(value) > MAX_INSTRUCTIONS:
            raise ValueError(f"Kişisel talimat en çok {MAX_INSTRUCTIONS} karakter olabilir.")
        return value.strip()
    if key == "max_tokens":
        return max(256, min(int(value), 32768))
    if not isinstance(value, type(DEFAULTS[key])):
        raise ValueError(f"{key}: geçersiz değer {value!r}")
    return value


class Settings:
    def __init__(self, path: Path | None = None):
        self.path = path or home() / "settings.json"
        self.lock = threading.RLock()
        self.data = json.loads(json.dumps(DEFAULTS))
        if self.path.is_file():
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:  # bozuk dosya kaybolmasın, yanına taşınsın
                os.replace(self.path, self.path.with_suffix(".bozuk.json"))
                stored = {}
            for key, value in stored.items():
                try:
                    self.data[key] = validate(key, value)
                except (ValueError, TypeError):
                    continue  # eski sürümden kalan ya da elle bozulmuş değer: varsayılan kalır

    def __getitem__(self, key: str):
        return self.data[key]

    def update(self, changes: dict) -> None:
        checked = {k: validate(k, v) for k, v in changes.items()}
        with self.lock:
            self.data.update(checked)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def models_dir(self) -> Path:
        path = Path(self["models_dir"]) if self["models_dir"] else home() / "models"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def library_dir(self) -> Path:
        """Geliştirmede (BILGE_KAGAN_HOME) varsayılan klasör veri klasörünün içindedir: kullanıcının kütüphanesi ancak
        açıkça seçilirse açılır."""
        if self["library_dir"]:
            return Path(self["library_dir"])
        return (home() if os.environ.get("BILGE_KAGAN_HOME") else Path.home()) / "local-library"
