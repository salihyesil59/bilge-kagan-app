"""Kullanıcının kendi açtığı OpenAI uyumlu sunucu (llama-server, Unsloth Studio, LM Studio, vLLM…).

Remote, llama.Server'ın sohbette kullanılan yüzünü taşır; böylece Agent ikisini ayırt etmez."""

from __future__ import annotations

import ctypes
import io
import json
import math
import re
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path
from urllib.parse import urlsplit

from bilge_kagan.llama import ServerError
from bilge_kagan.paths import home

DEFAULT_CTX = 8192  # sunucu bağlam boyutunu bildirmezse
FIELDS = ("messages", "stream", "max_tokens", "temperature", "top_p", "presence_penalty", "tools")


def address(text: str) -> str:
    """ "127.0.0.1:8080", "127.0.0.1 8080" ya da "http://host:8080/v1" → "http://host:8080"."""
    text = re.sub(r"^(\S+)\s+(\d+)$", r"\1:\2", text.strip())
    text = text if "://" in text else f"http://{text}"
    try:
        parts = urlsplit(text)
        valid = parts.scheme in ("http", "https") and parts.hostname and (parts.port is None or parts.port > 0)
    except ValueError:  # bozuk port
        valid = False
    if not valid or re.search(r"\s", text) or parts.username or parts.query or parts.fragment:
        raise ValueError("Adres geçersiz. Örnek: 127.0.0.1:8080")
    return text.rstrip("/").removesuffix("/v1")


# -- API anahtarı ------------------------------------------------------------
# settings.json'a yazılmaz: Windows'un kullanıcı hesabına bağlı şifrelemesiyle (DPAPI) ayrı dosyada durur.


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _crypt(name: str, raw: bytes) -> bytes:
    source, out = _Blob(len(raw), ctypes.create_string_buffer(raw, len(raw))), _Blob()
    function = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(out)):  # 1: pencere açma
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.windll.kernel32.LocalFree(out.data)


def _key_file() -> Path:
    return home() / "remote.key"


def save_key(key: str) -> None:
    key = key.strip()
    if not key:
        return _key_file().unlink(missing_ok=True)
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise ValueError("API anahtarında geçersiz karakter var.")
    _key_file().write_bytes(_crypt("CryptProtectData", key.encode()))


def has_key() -> bool:
    return _key_file().is_file()


def load_key() -> str:
    if not has_key():
        return ""
    try:
        return _crypt("CryptUnprotectData", _key_file().read_bytes()).decode()
    except OSError as e:  # dosya başka bir Windows hesabından
        raise ServerError("Kayıtlı API anahtarı okunamadı. Anahtarı yeniden girin.") from e


# -- bağlantı ----------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Yönlendirme izlenmez: anahtar ve sohbet, kullanıcının yazmadığı bir adrese gitmesin."""

    def redirect_request(self, *args):
        return None


_open = urllib.request.build_opener(_NoRedirect).open


class Remote:
    proc = None  # süreci kullanıcı yönetir
    prefill = False  # yarım bırakılmış cevabı sürdürme OpenAI standardında yok

    def __init__(self) -> None:
        self.url, self.model, self.models = "", "", []
        self.state, self.error = "stopped", ""  # llama.Server ile aynı durumlar
        self._key = ""

    def alive(self) -> bool:
        return self.state == "ready"

    def crashed(self) -> bool:
        return False

    def stop(self) -> None:
        self.state = "stopped"

    def _request(self, path: str, body: dict | None = None, timeout: float = 10):
        headers = {"Content-Type": "application/json", "User-Agent": "BilgeKagan"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        data = None if body is None else json.dumps(body).encode()
        return _open(urllib.request.Request(self.url + path, data=data, headers=headers), timeout=timeout)

    def connect(self, url: str, key: str, model: str) -> int:
        """Sunucunun modellerini okur, kullanılacak modeli seçer ve bağlam boyutunu döndürür."""
        self.url, self._key, self.models = url, key, []
        self.state, self.error = "starting", ""
        try:
            entries = self._list()
        except ServerError as e:
            self.state, self.error = "error", str(e)
            raise
        self.models = [str(m["id"]) for m in entries]
        self.model = model if model in self.models else self.models[0]
        ctx = self._context(entries[self.models.index(self.model)])
        self.state = "ready"
        return ctx

    def _list(self) -> list[dict]:
        try:
            with self._request("/v1/models") as r:
                data = json.loads(r.read())
            entries = [m for m in data["data"] if m["id"]]
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise ServerError(
                    "Sunucu API anahtarını kabul etmedi." if self._key else "Sunucu API anahtarı istiyor."
                ) from e
            raise ServerError(f"Sunucu /v1/models isteğine HTTP {e.code} yanıtı verdi.") from e
        except OSError as e:
            raise ServerError(f"{self.url} adresine bağlanılamadı. Sunucu açık mı?") from e
        except (ValueError, KeyError, TypeError) as e:
            raise ServerError("Bu adresteki sunucu OpenAI uyumlu yanıt vermedi.") from e
        if not entries:
            raise ServerError("Sunucuda yüklü model yok.")
        return entries

    def _context(self, entry: dict) -> int:
        """Bağlam boyutu OpenAI standardında yok: vLLM model listesinde, llama-server /props'ta bildirir."""
        found = entry.get("max_model_len")
        if not found:
            try:
                with self._request("/props", timeout=3) as r:
                    found = json.loads(r.read())["default_generation_settings"]["n_ctx"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return found if isinstance(found, int) and found >= 2048 else DEFAULT_CTX

    def post(self, path: str, body: dict, timeout: float = 600):
        if path == "/tokenize":  # standartta yok: Türkçe metin için temkinli tahmin
            return io.BytesIO(json.dumps({"tokens": [0] * math.ceil(len(body["content"]) / 2.5)}).encode())
        # standart dışı alanları bazı sunucular reddeder
        sent = {k: body[k] for k in FIELDS if k in body}
        sent["messages"] = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in body["messages"]]
        return self._request(path, {"model": self.model, **sent}, timeout)
