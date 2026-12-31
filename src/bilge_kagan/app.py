"""Uygulamanın girişi: motoru ve yerel API'yi başlatır, pencereyi açar."""

from __future__ import annotations

import argparse
import ctypes
import os
import secrets
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

import uvicorn

from bilge_kagan import api, llama
from bilge_kagan.engine import Engine
from bilge_kagan.paths import sub

TITLE = "Bilge Kağan"
ERROR_ALREADY_EXISTS = 183


def message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x30)


def already_running() -> bool:
    """İkinci kopya açılmaz; açık pencere öne getirilir. İki kopya aynı indeksi ve ekran kartını paylaşamaz."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = ctypes.c_void_p
    kernel.CreateMutexW(None, False, "BilgeKaganTekKopya")  # süreç bitince Windows bırakır
    if ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
        return False
    user = ctypes.windll.user32
    if window := user.FindWindowW(None, TITLE):
        user.ShowWindow(window, 9)
        user.SetForegroundWindow(window)
    return True


class _Flash(ctypes.Structure):  # FLASHWINFO
    _fields_ = [
        ("size", wintypes.UINT),
        ("window", wintypes.HWND),
        ("flags", wintypes.DWORD),
        ("count", wintypes.UINT),
        ("timeout", wintypes.DWORD),
    ]


def flash() -> None:
    """Pencere öne gelene kadar görev çubuğundaki simgesi dikkat çeker."""
    user = ctypes.WinDLL("user32")
    user.FindWindowW.restype = wintypes.HWND
    if window := user.FindWindowW(None, TITLE):
        flags = 0x2 | 0xC  # FLASHW_TRAY | FLASHW_TIMERNOFG
        user.FlashWindowEx(ctypes.byref(_Flash(ctypes.sizeof(_Flash), window, flags, 3, 0)))


def serve(engine: Engine, dialogs: api.Dialogs, port: int = 0, token: str = "") -> tuple[uvicorn.Server, str]:
    """API'yi bir iş parçacığında başlatır; sunucuyu ve oturum anahtarlı adresi döndürür."""
    token = token or secrets.token_urlsafe(32)
    port = port or llama.free_port()
    config = uvicorn.Config(
        api.create(engine, token, dialogs), host="127.0.0.1", port=port, log_config=None, access_log=False
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, name="api", daemon=True).start()
    deadline = time.monotonic() + 20
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("Yerel sunucu açılamadı.")
        time.sleep(0.05)
    return server, f"http://127.0.0.1:{port}/?token={token}"


def window(url: str, dialogs: api.Dialogs, engine: Engine) -> None:
    import webview

    win = webview.create_window(TITLE, url, width=1180, height=800, min_size=(760, 560), text_select=True)

    def choose_files(types: tuple[str, ...], many: bool) -> list[str]:
        return list(win.create_file_dialog(webview.FileDialog.OPEN, allow_multiple=many, file_types=types) or [])

    def choose_folder() -> str:
        return (win.create_file_dialog(webview.FileDialog.FOLDER) or [""])[0]

    def choose_save(name: str) -> str:
        suffix = Path(name).suffix
        types = (f"{api.SAVED_AS[suffix]} (*{suffix})",)
        found = win.create_file_dialog(webview.FileDialog.SAVE, save_filename=name, file_types=types)
        return (found if isinstance(found, str) else found[0]) if found else ""

    dialogs.file, dialogs.folder, dialogs.save = choose_files, choose_folder, choose_save
    dialogs.flash = flash
    engine.updates.quit = win.destroy
    webview.start(gui="edgechromium", private_mode=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="bilge-kagan")
    parser.add_argument("--no-window", action="store_true", help="yalnızca API (geliştirme): adresi yazar")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if sys.stdout is None:  # pencereli exe'de konsol yok; yazılanlar günlüğe gider
        sys.stdout = sys.stderr = (sub("logs") / "app.log").open("w", encoding="utf-8", buffering=1)
    if not args.no_window and already_running():
        return
    engine = None
    try:
        engine = Engine()
        dialogs = api.Dialogs()
        server, url = serve(engine, dialogs, args.port, os.environ.get("BILGE_KAGAN_TOKEN", ""))
        engine.load()
        engine.updates.start(engine.settings["check_updates"] == "on")
        engine.check_models()
        if args.no_window:
            print(url, flush=True)
            while server.started:
                time.sleep(1)
        else:
            window(url, dialogs, engine)
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        if args.no_window:
            raise
        message_box(f"Uygulama açılamadı. Ayrıntılar: {sub('logs') / 'app.log'}")
    finally:
        if engine:
            engine.close()
        sys.stdout.flush()
        os._exit(0)  # bekleyen indirme ve akış iş parçacıkları kapanışı geciktirmesin


if __name__ == "__main__":
    main()
