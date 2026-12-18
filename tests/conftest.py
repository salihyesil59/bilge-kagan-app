from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """Her test kendi boş veri ve kütüphane klasörüyle çalışır; kullanıcının gerçek dosyalarına dokunulmaz."""
    path = tmp_path / "home"
    monkeypatch.setenv("BILGE_KAGAN_HOME", str(path))
    monkeypatch.setenv("LOCAL_LIBRARY_DIR", str(tmp_path / "library"))
    monkeypatch.setenv("LOCAL_LIBRARY_ZIM_DIR", str(tmp_path / "zim"))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    (tmp_path / "library").mkdir()
    return path
