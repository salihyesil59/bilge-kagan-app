from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bilge_kagan import downloads, runtime
from bilge_kagan.downloads import DownloadError, Jobs, Paused, fetch
from bilge_kagan.hardware import Gpu, Hardware, backend_for, resolve
from bilge_kagan.models import Models, catalog
from bilge_kagan.runtime import Runtime, pick
from bilge_kagan.settings import Settings


@pytest.fixture
def files():
    """Range destekli küçük bir dosya sunucusu: files["ad"] = içerik; cut > 0 ise ilk yanıt orada kesilir."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = server.files[self.path.strip("/")]
            start = int((self.headers.get("Range") or "bytes=0-")[6:-1])
            server.starts.append(start)
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body) - start))
            self.end_headers()
            part = body[start:]
            if server.cut:
                part, server.cut = part[: server.cut], 0
            self.wfile.write(part)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.files, server.starts, server.cut = {}, [], 0
    server.url = f"http://127.0.0.1:{server.server_port}/"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


BODY = bytes(range(256)) * 20000
SHA = hashlib.sha256(BODY).hexdigest()


def test_download_continues_after_a_cut_connection(files, tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "RETRIES", 3)
    files.files["m"], files.cut = BODY, 3_000_000
    fetch(files.url + "m", tmp_path / "m", SHA, len(BODY))
    assert (tmp_path / "m").read_bytes() == BODY
    assert files.starts[0] == 0 and files.starts[1] > 0


def test_paused_download_resumes_from_part_file(files, tmp_path):
    files.files["m"] = BODY
    stop = threading.Event()
    with pytest.raises(Paused):
        fetch(files.url + "m", tmp_path / "m", SHA, len(BODY), stop, lambda n: stop.set())
    part = (tmp_path / "m.part").stat().st_size
    assert 0 < part < len(BODY)
    fetch(files.url + "m", tmp_path / "m", SHA, len(BODY))
    assert files.starts == [0, part]
    assert (tmp_path / "m").read_bytes() == BODY


def test_complete_part_file_is_only_verified(files, tmp_path):
    files.files["m"] = BODY
    (tmp_path / "m.part").write_bytes(BODY)
    fetch(files.url + "m", tmp_path / "m", SHA, len(BODY))
    assert (tmp_path / "m").read_bytes() == BODY


def test_corrupt_download_is_rejected(files, tmp_path):
    files.files["m"] = BODY[:-1] + b"x"
    with pytest.raises(DownloadError, match="bozuk"):
        fetch(files.url + "m", tmp_path / "m", SHA, len(BODY))
    assert not list(tmp_path.glob("m*"))


def test_settings_reject_bad_values_and_survive_a_broken_file(home):
    s = Settings()
    s.update({"ctx": "16384", "kv_type": "f16"})
    assert Settings()["ctx"] == 16384
    for key, value in (("ctx", 5), ("kv_type", "q2"), ("yok", 1), ("repeat_penalty", 0.5), ("ctx", "abc")):
        with pytest.raises(ValueError):
            s.update({key: value})
    s.path.write_text('{"ctx": 1, "kv_type": "q4_0"}', encoding="utf-8")
    assert (Settings()["ctx"], Settings()["kv_type"]) == ("auto", "q4_0")
    s.path.write_text("{bozuk", encoding="utf-8")
    assert Settings()["kv_type"] == "auto"
    assert s.path.with_suffix(".bozuk.json").is_file()


@pytest.mark.parametrize(
    "vram, quant, ctx, device",
    [
        (16384, "Q8_0", 40960, "gpu"),
        (8188, "IQ4_XS", 24576, "cpu"),
        (6144, "IQ3_XXS", 16384, "cpu"),
        (0, "IQ4_XS", 8192, "cpu"),
    ],
)
def test_auto_settings(vram, quant, ctx, device):
    hw = Hardware("cpu", 8, 32000, [Gpu("g", "amd", vram)])
    cfg = resolve(hw, Settings())
    assert (cfg["chat_model"], cfg["ctx"], cfg["embed_device"]) == (f"Kagan-Bilge-9B-{quant}", ctx, device)


def test_auto_prefers_the_smallest_model_with_little_ram():
    assert resolve(Hardware("cpu", 4, 8000), Settings())["chat_model"] == "Kagan-Bilge-9B-IQ3_XXS"


@pytest.mark.parametrize(
    "vendor, cuda, wanted, backend",
    [
        ("nvidia", "13.5", "auto", "cuda-13"),
        ("nvidia", "13.0", "auto", "cuda-12"),
        ("nvidia", "11.8", "auto", "vulkan"),
        ("amd", "", "auto", "vulkan"),
        ("amd", "", "rocm", "rocm"),
        ("nvidia", "13.5", "cpu", "cpu"),
    ],
)
def test_backend(vendor, cuda, wanted, backend):
    assert backend_for(Hardware("c", 8, 16000, [Gpu("g", vendor, 8192, cuda)]), wanted) == backend


def test_catalog_has_a_package_for_every_backend():
    for backend in runtime.PATTERNS:
        main, cudart = pick(catalog()["runtime"], backend)
        assert main["sha256"] and bool(cudart) == backend.startswith("cuda")


def release(files, tag, exe=b"exe"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("llama-server.exe", exe)
    name = f"llama-{tag}-bin-win-vulkan-x64.zip"
    files.files[name] = buf.getvalue()
    sha = hashlib.sha256(buf.getvalue()).hexdigest()
    return {"tag": tag, "assets": [{"name": name, "url": files.url + name, "size": len(buf.getvalue()), "sha256": sha}]}


def run(job):
    job.thread.join(20)
    return job


def test_runtime_update_rollback_and_repair(files, monkeypatch):
    rt = Runtime(s := Settings(), Jobs())
    monkeypatch.setattr(runtime, "latest_release", lambda: release(files, "b1"))
    assert run(rt.install("vulkan", latest=True)).state == "done"
    assert s["runtime"] == "b1-vulkan"

    def broken(runtime_id):
        raise RuntimeError("açılmadı")

    monkeypatch.setattr(runtime, "latest_release", lambda: release(files, "b2"))
    job = run(rt.install("vulkan", latest=True, check=broken))
    assert job.state == "error" and "önceki sürümde" in job.error
    assert s["runtime"] == "b1-vulkan"

    assert run(rt.install("vulkan", latest=True)).state == "done"
    assert (s["runtime"], s["runtime_previous"]) == ("b2-vulkan", "b1-vulkan")
    rt.activate("b1-vulkan")
    assert (s["runtime"], s["runtime_previous"]) == ("b1-vulkan", "b2-vulkan")

    rt.command()[0].unlink()  # llama-server.exe kayboldu
    assert rt.active()["ok"] is False
    with pytest.raises(FileNotFoundError, match="onarın"):
        rt.command()
    monkeypatch.setattr(runtime, "latest_release", lambda: release(files, "b1"))
    assert run(rt.install("vulkan", latest=True)).state == "done"
    assert rt.active()["ok"] is True


def test_local_gguf(tmp_path):
    models = Models(Settings(), Jobs())
    good, bad = tmp_path / "x.gguf", tmp_path / "y.gguf"
    good.write_bytes(b"GGUF1234")
    bad.write_bytes(b"nope")
    with pytest.raises(ValueError):
        models.add_local(str(bad))
    m = models.add_local(str(good))
    models.add_local(str(good))
    assert [x["id"] for x in models.all() if x["local"]] == [m["id"]]
    cfg = resolve(Hardware("c", 8, 16000, [Gpu("g", "amd", 8192)]), {**Settings().data, "chat_model": m["id"]}, m)
    assert cfg["ctx"] == 8192 and not cfg["fits"]
    models.delete(m["id"])
    assert good.is_file() and not [x for x in models.all() if x["local"]]


def test_catalog_json_is_complete():
    for m in catalog()["models"]:
        assert len(m["sha256"]) == 64 and m["size"] > 1e8 and "/resolve/main/" not in m["url"], json.dumps(m)


def test_development_home_never_opens_the_users_library(home):
    assert Settings().library_dir() == home / "local-library"


def hub_model(tmp_path, monkeypatch, content: bytes = b"GGUF" + BODY):
    """Katalogdaki ilk sohbet modelini küçük bir dosyayla değiştirir ve onu sahte Hugging Face klasörüne koyar."""
    m = {**catalog()["models"][0], "size": len(content), "sha256": hashlib.sha256(b"GGUF" + BODY).hexdigest()}
    monkeypatch.setattr("bilge_kagan.models.catalog", lambda: {**catalog(), "models": [m, *catalog()["models"][1:]]})
    path = tmp_path / "hub" / "models--a--b" / "snapshots" / "abc" / m["file"]
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    return m["id"], path


def test_model_in_the_hugging_face_cache_is_used_in_place(tmp_path, monkeypatch):
    model_id, path = hub_model(tmp_path, monkeypatch)
    models = Models(Settings(), Jobs())
    assert models.all()[0]["found"] == str(path) and not models.all()[0]["installed"]
    assert run(models.download(model_id)).state == "done"
    m = Models(Settings(), Jobs()).get(model_id)  # yeniden açılınca da hatırlanır
    assert m["installed"] and m["external"] and m["path"] == str(path)
    assert not list(Settings().models_dir().iterdir())  # kopyalanmaz
    models.delete(model_id)
    assert path.is_file() and not models.get(model_id)["installed"] and models.all()[0]["found"]
    run(models.download(model_id))
    path.unlink()
    assert not models.get(model_id)["installed"]


def test_different_file_with_the_same_name_and_size_is_refused(tmp_path, monkeypatch):
    model_id, path = hub_model(tmp_path, monkeypatch, b"GGUF" + bytes(len(BODY)))
    models = Models(Settings(), Jobs())
    job = run(models.download(model_id))
    assert job.state == "error" and "farklı" in job.error
    assert path.is_file() and not models.found and not models.get(model_id)["installed"]


def test_updated_model_from_its_own_repo_is_used(tmp_path, monkeypatch):
    """Model güncellenince boyutu ve özeti katalogdakinden ayrılır; kendi deposundan indiyse yine tanınır."""
    model_id, path = hub_model(tmp_path, monkeypatch)
    path.write_bytes(b"GGUF yeni" + BODY)
    models = Models(Settings(), Jobs())
    assert models.scan() == 0  # başka birinin deposu

    new = tmp_path / "hub" / "models--salihyesil59--Kagan-Bilge-9B-GGUF" / "snapshots" / "yeni" / path.name
    new.parent.mkdir(parents=True)
    path.rename(new)
    models.settings.update({"chat_model": models.add_local(str(new))["id"]})  # önceden elle eklenmiş
    assert models.scan() == 1 and models.found[model_id] == new
    assert run(models.download(model_id)).state == "done"
    assert models.get(model_id)["path"] == str(new) and models.scan() == 0
    assert models.settings["chat_model"] == model_id and not models.settings["local_models"]

    moved = new.parent.parent / "daha yeni" / new.name
    moved.parent.mkdir()
    new.rename(moved)  # bir sonraki güncelleme: kayıtlı yol artık yok
    assert not models.get(model_id)["installed"] and models.scan() == 1
    assert models.choose(str(moved)) == model_id


def publish(monkeypatch, content: bytes) -> list[str]:
    """Hugging Face'teki sürümü değiştirir; indirilen adreslerin listesini döndürür."""
    urls = []

    def published(page):
        files = [m["file"] for m in catalog()["models"] if m["page"] == page]
        new = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest(), "url": "yeni"}
        return {files[0]: new}

    def fetch(url, dest, sha256, size, stop, progress):
        urls.append(url)
        dest.write_bytes(content)
        return dest

    monkeypatch.setattr("bilge_kagan.models.published", published)
    monkeypatch.setattr("bilge_kagan.models.fetch", fetch)
    return urls


def test_installed_model_is_updated_from_hugging_face(tmp_path, monkeypatch):
    model_id, path = hub_model(tmp_path, monkeypatch)
    models = Models(Settings(), Jobs())
    run(models.download(model_id))
    with pytest.raises(ValueError, match="yeni sürümü yok"):
        models.update(model_id, nullcontext)
    new = b"GGUF yeni" + BODY
    urls = publish(monkeypatch, new)
    assert models.check() == 1 and models.outdated() == [model_id]
    assert run(models.update(model_id, nullcontext)).state == "done"
    m = Models(Settings(), Jobs()).get(model_id)  # yeniden açılınca da güncel görünür
    own = Settings().models_dir() / path.name
    assert urls == ["yeni"] and m["path"] == str(own) and own.read_bytes() == new
    assert not m["outdated"] and not m["external"] and path.is_file()  # kullanıcının dosyasına dokunulmaz

    publish(monkeypatch, b"GGUF daha" + BODY)  # boyutu aynı, içeriği farklı
    assert models.check() == 1
    models.delete(model_id)
    assert not own.exists() and not models.outdated()


def test_update_already_on_the_computer_is_not_downloaded(tmp_path, monkeypatch):
    model_id, path = hub_model(tmp_path, monkeypatch)
    own = Settings().models_dir() / path.name
    own.write_bytes(path.read_bytes())  # sürüm kaydı olmayan eski kurulum
    new = b"GGUF yeni" + BODY
    path.write_bytes(new)
    urls = publish(monkeypatch, new)
    models = Models(Settings(), Jobs())
    assert models.check() == 1
    assert run(models.update(model_id, nullcontext)).state == "done"
    assert not urls and not own.exists() and models.get(model_id)["path"] == str(path) and not models.outdated()


def test_update_check_without_internet(monkeypatch):
    def offline(page):
        raise OSError

    monkeypatch.setattr("bilge_kagan.models.published", offline)
    with pytest.raises(ValueError, match="ulaşılamadı"):
        Models(Settings(), Jobs()).check()


def test_chosen_file_is_recognised_as_a_catalog_model(tmp_path, monkeypatch):
    model_id, path = hub_model(tmp_path, monkeypatch)
    moved = path.rename(tmp_path / "baska ad.gguf")
    models = Models(Settings(), Jobs())
    assert not models.found
    with pytest.raises(ValueError, match="arama modeli"):
        models.choose(str(moved), "embed")
    assert models.choose(str(moved), "chat") == model_id and models.found[model_id] == moved
    assert run(models.download(model_id)).state == "done"
    assert models.get(model_id)["path"] == str(moved)
    other = tmp_path / "baska model.gguf"
    other.write_bytes(b"GGUF1234")
    assert models.choose(str(other)).startswith("yerel-")
