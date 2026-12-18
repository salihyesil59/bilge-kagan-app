from __future__ import annotations

import hashlib

import pytest

from bilge_kagan import update
from bilge_kagan.downloads import Jobs
from bilge_kagan.update import Updates, version

BODY = b"kurulum"


def release(tag="v9.10.0", **asset) -> dict:
    setup = {
        "name": "BilgeKagan-Setup-9.10.0.exe",
        "url": "x",
        "size": len(BODY),
        "sha256": hashlib.sha256(BODY).hexdigest(),
    }
    return {"version": tag.removeprefix("v"), "page": "p", "notes": "", "setup": {**setup, **asset}}


@pytest.fixture
def updates(home, monkeypatch):
    u = Updates(Jobs())
    u.installed = True
    u.ran, u.closed = [], []
    u.quit = lambda: u.closed.append(True)
    monkeypatch.setattr(update, "run_setup", u.ran.append)
    monkeypatch.setattr(update, "latest", release)
    return u


def test_versions_are_compared_as_numbers():
    assert version("v0.10.0") > version("0.9.1") > version("0.9")
    assert version("deneme") == ()


def test_new_version_is_downloaded_verified_and_started(updates, tmp_path, monkeypatch):
    def fetch(url, dest, sha256, size, stop, progress):
        dest.write_bytes(BODY)
        return dest

    monkeypatch.setattr(update, "fetch", fetch)
    updates.check()
    assert updates.info()["version"] == "9.10.0" and updates.info()["installable"]
    updates.install().thread.join(5)
    assert [p.name for p in updates.ran] == ["BilgeKagan-Setup-9.10.0.exe"] and updates.closed
    updates.start(automatic=False)  # sonraki açılış
    assert not list(updates.folder.iterdir())


def test_failed_download_starts_nothing(updates, monkeypatch):
    def fetch(*args):
        raise update.urllib.error.URLError("kesildi")

    monkeypatch.setattr(update, "fetch", fetch)
    updates.check()
    job = updates.install()
    job.thread.join(5)
    assert job.state == "error" and not updates.ran and not updates.closed


@pytest.mark.parametrize("found", [None, release("v0.0.1"), release("deneme"), release(sha256="")])
def test_nothing_is_installed_without_a_newer_verifiable_version(updates, monkeypatch, found):
    monkeypatch.setattr(update, "latest", lambda: found)
    updates.check()
    assert not updates.info()["installable"]
    with pytest.raises(ValueError):
        updates.install()


def test_no_connection_is_not_an_exception(updates, monkeypatch):
    def broken():
        raise OSError

    monkeypatch.setattr(update, "latest", broken)
    updates.check()
    assert updates.info()["state"] == "error" and not updates.info()["version"]
