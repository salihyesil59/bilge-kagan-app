"""Uygulamanın dosya yerleri. BILGE_KAGAN_HOME veri klasörünü değiştirir (testler ve geliştirme)."""

from __future__ import annotations

import os
from pathlib import Path

PACKAGE = Path(__file__).parent
UI = PACKAGE / "ui"


def home() -> Path:
    root = os.environ.get("BILGE_KAGAN_HOME")
    path = Path(root) if root else Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "BilgeKagan"
    path.mkdir(parents=True, exist_ok=True)
    return path


def sub(name: str) -> Path:
    path = home() / name
    path.mkdir(parents=True, exist_ok=True)
    return path
