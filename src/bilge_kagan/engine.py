"""Uygulamanın parçalarını bir arada tutar: ayarlar, indirmeler, model sunucuları, kütüphane ve sohbetler."""

from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from bilge_kagan import hardware, llama, remote
from bilge_kagan.agent import Agent, explain, wants_summary
from bilge_kagan.downloads import Jobs
from bilge_kagan.library import LibraryService
from bilge_kagan.models import Models
from bilge_kagan.paths import home
from bilge_kagan.runtime import Runtime
from bilge_kagan.settings import Settings, validate
from bilge_kagan.store import Store
from bilge_kagan.update import Updates

# Arama modeli işlemcideyken çok parça birikirse (ölçüm: GPU 30, CPU 0,3 parça/sn) sohbet boştayken GPU'ya alınır.
BULK_MIN = 300  # parça
BULK_IDLE = 60  # saniye: son cevaptan sonra beklenen süre
BULK_STALL = 180  # saniye: ilerleme yoksa vazgeçilir
BULK_CHECK = 5  # saniye


class Busy(Exception):
    """Şu anda yapılamayan istek; metni kullanıcıya gösterilir."""


class Engine:
    def __init__(self) -> None:
        self.settings = Settings()
        self.jobs = Jobs()
        self.models = Models(self.settings, self.jobs)
        self.runtime = Runtime(self.settings, self.jobs)
        self.store = Store()
        self.updates = Updates(self.jobs)
        self.hw = hardware.detect()
        self.local = llama.Server("chat")
        self.remote = remote.Remote()
        self.embed = llama.Server("embed")
        self.library = LibraryService(self.settings.library_dir(), lambda: self.settings["ocr"] == "on")
        self.ctx = 0  # sohbet modelinin gerçekte açıldığı bağlam
        self.notice = ""
        self._wanted = False  # modelleri kullanıcı yükler; açılışta yüklenmez
        self._running: dict[str, list[str]] = {}  # açık sunucuların komut satırı
        self._loading = threading.Lock()
        self._answering = threading.Lock()
        self._writing = False
        self._stop = threading.Event()
        self._closed = False
        self._active = time.monotonic()  # sohbetin en son kullanıldığı an
        self._bulk_ok = True
        self._bulk_left = (0, 0.0)  # bekleyen parça ve bu sayının değiştiği an
        self._bulk_thread: threading.Thread | None = None

    @property
    def chat(self) -> llama.Server | remote.Remote:
        """Sohbetin kullandığı sunucu: uygulamanın açtığı llama-server ya da kullanıcının dış sunucusu."""
        return self.remote if self.settings["remote_on"] else self.local

    # -- ayarlar ---------------------------------------------------------------

    def config(self) -> dict:
        """ "auto" değerleri çözülmüş ayarlar."""
        return self.preview({})

    def preview(self, changes: dict) -> dict:
        """Kaydedilmemiş ayarlarla ne seçileceği (ayar ekranındaki bellek tahmini)."""
        draft = {**self.settings.data, **{k: validate(k, v) for k, v in changes.items()}}
        local = any(m["id"] == draft["chat_model"] for m in draft["local_models"])
        return hardware.resolve(self.hw, draft, self.models.get(draft["chat_model"]) if local else None)

    def update_settings(self, changes: dict) -> None:
        self.settings.update(changes)
        if "library_dir" in changes:
            self.library.change_folder(self.settings.library_dir())
            self._running.pop("embed", None)
        if "ocr" in changes:
            self.library.wake()
        self.load()

    # -- kurulum ---------------------------------------------------------------

    def setup_plan(self) -> dict:
        """İlk açılışta kurulacaklar ve indirilecek toplam boyut."""
        self.models.find()
        cfg = self.config()
        wanted = [self.models.get(cfg["chat_model"]), self.models.get(cfg["embed_model"])]
        runtime = 0 if self._runtime_ok(cfg) else self.runtime.download_size(cfg["backend"])
        return {
            "size": runtime + sum(m["size"] for m in wanted if not m["installed"] and m["id"] not in self.models.found)
        }

    def choose_model(self, path: str, kind: str = "") -> None:
        """Bilgisayardan GGUF seçme. İlk açılışta seçilen dosya kullanılacak model olur; sonrasında listeye eklenir."""
        model_id = self.models.choose(path, kind)
        if not self.settings["setup_done"]:
            key = "embed_model" if kind == "embed" else "chat_model"
            if model_id != self.config()[key]:
                self.settings.update({key: model_id})
        elif not self.models.get(model_id)["installed"]:
            self.models.download(model_id)

    def _runtime_ok(self, cfg: dict) -> bool:
        active = self.runtime.active()
        return bool(active and active["ok"] and active["backend"] in (cfg["backend"], ""))

    def setup(self) -> None:
        """Eksikleri indirir, sonra modelleri açar. Yeniden çağrılınca kaldığı yerden sürer."""
        cfg = self.config()
        self.settings.library_dir().mkdir(parents=True, exist_ok=True)
        jobs = []
        if not self._runtime_ok(cfg):
            jobs.append(self.runtime.install(cfg["backend"]))
        for model_id in (cfg["chat_model"], cfg["embed_model"]):
            if not self.models.get(model_id)["installed"]:
                jobs.append(self.models.download(model_id))

        def finish() -> None:
            for job in jobs:
                job.thread.join()
            if all(job.state == "done" for job in jobs) and not self._closed:
                self.settings.update({"setup_done": True})
                self.start()

        threading.Thread(target=finish, name="setup", daemon=True).start()

    def skip_setup(self) -> None:
        """Hiçbir şey indirmeden uygulamayı açar: dış sunucu kullanacaklar için. Eksikler sonra da kurulabilir."""
        self.settings.library_dir().mkdir(parents=True, exist_ok=True)
        self.settings.update({"setup_done": True})
        self.load()

    def install_runtime(self, latest: bool) -> None:
        """Test edilmiş (onarım, backend değişimi) ya da en yeni llama.cpp'yi kurar. Model yüklüyse yeni sürümle yeniden
        açılır, değilse yüklenmez."""
        active = self.runtime.active()
        if active and not active["ok"]:  # onarımda eksik dosyaların yerine yazılacak
            self.close_servers()
        job = self.runtime.install(self.config()["backend"], latest, self._check_runtime)

        def finish() -> None:
            job.thread.join()
            with self._answering:  # süren cevap yarıda kesilmesin
                pass
            if not self._closed:
                self.load()

        threading.Thread(target=finish, name="runtime-finish", daemon=True).start()

    def _check_runtime(self, runtime_id: str) -> None:
        """Yeni sürüm açılıyor mu? Model yüklenmez: modelleri yalnızca kullanıcı yükler."""
        exe, env = self.runtime.command(runtime_id)
        subprocess.run(
            [str(exe), "--version"], env=env, check=True, timeout=60, capture_output=True,
            creationflags=hardware.NO_WINDOW,
        )  # fmt: skip

    def _start_chat(self, exe: Path, env: dict, model: str, cfg: dict) -> None:
        self.notice = ""
        self.ctx = llama.start_chat(self.chat, exe, env, model, cfg)
        self._active = time.monotonic()
        if self.ctx < cfg["ctx"]:
            self.notice = f"Bellek yetmediği için bağlam {cfg['ctx']} yerine {self.ctx} token ile açıldı."

    def update_model(self, model_id: str) -> None:
        """Modelin Hugging Face'teki yeni sürümünü kurar; model yüklüyse yeni dosyayla yeniden açar."""
        job = self.models.update(model_id, self._idle)

        def finish() -> None:
            job.thread.join()
            if not self._closed:
                self.load()

        threading.Thread(target=finish, name="model-finish", daemon=True).start()

    @contextmanager
    def _idle(self, model_id: str) -> Iterator[None]:
        """Süren cevabı bekler ve dosyası değişecek modeli kapatır: Windows açık dosyayı değiştirtmez."""
        with self._answering, self._loading:
            cfg = self.config()
            if model_id in (cfg["chat_model"], cfg["embed_model"]):
                self.close_servers()
            yield

    def check_models(self) -> None:
        """Açılışta, ayara göre: model güncellemelerine bakar, istenmişse kurar (arka planda)."""
        wanted = self.settings["model_updates"]

        def work() -> None:
            try:
                self.models.check()
            except ValueError:  # internet yok; Modeller sayfasından yeniden denenebilir
                return
            if wanted == "install":
                for model_id in self.models.outdated():
                    self.update_model(model_id)

        if wanted != "off":
            threading.Thread(target=work, name="model-check", daemon=True).start()

    def rollback(self) -> None:
        self.runtime.activate(self.settings["runtime_previous"])
        self.load()

    # -- model sunucuları --------------------------------------------------------

    def start(self) -> None:
        """Kullanıcı modeli yükledi: sohbet ve arama modelleri açılır, çıkarılana kadar açık kalır."""
        self._wanted = True
        if self.chat.state in ("stopped", "error"):
            self.chat.state, self.chat.error = "starting", ""  # arama modeli önce açılır; bu arada da görünsün
        self.load()

    def eject(self) -> None:
        """Modelleri bellekten çıkarır; süren yüklemeyi ve cevabı da durdurur."""
        self._wanted = False
        self._stop.set()
        if self._answering.acquire(timeout=3):  # yarım cevap hata vermeden kaydedilsin
            self._answering.release()
        self.close_servers()
        with self._loading:  # tam bu sırada açılan sunucu kalmasın
            if not self._wanted:
                self.close_servers()

    def load(self) -> None:
        """Kütüphaneyi başlatır, yüklü modelleri ayarlara uygun hâle getirir (arka planda); değişmeyen sunucu yeniden
        açılmaz."""
        threading.Thread(target=self._load, name="load", daemon=True).start()

    def _load(self) -> None:
        with self._loading:
            if self._closed or not self.settings["setup_done"]:
                return
            self.library.start()
            if self._bulk_thread is None:
                self._bulk_thread = threading.Thread(target=self._bulk_loop, name="bulk", daemon=True)
                self._bulk_thread.start()
            if not self._wanted:
                self.close_servers()
                return
            cfg = self.config()
            try:
                exe, env = self.runtime.command()
            except FileNotFoundError as e:
                if self.settings["remote_on"]:  # llama.cpp olmadan da sohbet edilir, kelime araması çalışır
                    self._connect_remote()
                else:
                    self.chat.state, self.chat.error = "error", str(e)
                return
            self._load_embed(exe, env, cfg)
            if self._wanted and self.settings["remote_on"]:
                self._connect_remote()
            elif self._wanted:
                self._load_chat(exe, env, cfg)

    def _connect_remote(self) -> None:
        self.local.stop()
        url, model, ctx = (self.settings[k] for k in ("remote_url", "remote_model", "remote_ctx"))
        wanted = ["remote", url, model, str(ctx)]
        if self.remote.alive() and self._running.get("chat") == wanted:
            return
        self._stop.set()
        self.notice = ""
        try:
            found = self.remote.connect(url, remote.load_key(), model)
            self.ctx = found if ctx == "auto" else ctx
            self._running["chat"] = wanted
        except llama.ServerError as e:
            self.remote.state, self.remote.error = "error", str(e)
            self._running.pop("chat", None)

    def use_remote(self, address: str, key: str | None) -> None:
        """Dış sunucuya geçer. key None: kayıtlı anahtar kalır; ama başka bir adrese gönderilmez."""
        url = remote.address(address)
        moved = url != self.settings["remote_url"]
        if key is not None or moved:
            remote.save_key(key or "")
        self._stop.set()
        self._running.pop("chat", None)  # aynı adreste yeni anahtar da denensin
        self.remote.stop()
        self.settings.update({"remote_on": True, "remote_url": url, **({"remote_model": ""} if moved else {})})
        self.start()

    def use_local(self) -> None:
        self.eject()
        self.settings.update({"remote_on": False})

    def _load_chat(self, exe: Path, env: dict, cfg: dict) -> None:
        self.remote.stop()
        model = self.models.get(cfg["chat_model"])
        if not model["installed"]:
            self.chat.stop()
            self.chat.state = "error"
            self.chat.error = f"{model['name']} {model['quant']} indirilmemiş. Modeller sayfasından indirin."
            return
        wanted = [str(exe), *llama.chat_args(model["path"], cfg, cfg["ctx"])]
        if self.chat.alive() and self._running.get("chat") == wanted:
            return
        self._stop.set()  # süren cevap varsa bitsin
        try:
            self._start_chat(exe, env, model["path"], cfg)
            self._running["chat"] = wanted
        except (llama.ServerError, OSError):
            self._running.pop("chat", None)  # hata sunucunun durumunda; arayüz gösterir

    def _load_embed(self, exe: Path, env: dict, cfg: dict) -> None:
        model = self.models.get(cfg["embed_model"])
        if cfg["embed_device"] == "off" or not model["installed"]:
            self.embed.stop()
            self._running.pop("embed", None)
            self.library.connect("", "", "")
            return
        wanted = [str(exe), *llama.embed_args(model["path"], cfg)]
        if self.embed.alive() and self._running.get("embed") == wanted:
            return
        self.library.connect("", "", "")
        try:
            self.embed.start(exe, env, llama.embed_args(model["path"], cfg))
            self._running["embed"] = wanted
            self.library.connect(self.embed.url, self.embed.key, model["name"], cfg["embed_device"] == "gpu")
        except (llama.ServerError, OSError):
            self._running.pop("embed", None)  # kelime araması çalışmaya devam eder

    # -- toplu hazırlık ----------------------------------------------------------

    def _bulk_loop(self) -> None:
        while not self._closed:
            time.sleep(BULK_CHECK)
            self.chat.crashed()
            if self.embed.crashed():
                self.library.connect("", "", "")  # kelime araması çalışmaya devam eder
            self._bulk_step()

    def _bulk_step(self) -> None:
        """Çok parça bekliyorsa ve sohbet boştaysa ekran kartını arama modeline verir; iş bitince geri alır."""
        library, now = self.library.status(), time.monotonic()
        left = library["chunks"] - library["embedded"]
        if self.chat.state == "resting":
            if left != self._bulk_left[0]:
                self._bulk_left = (left, now)
            stalled = now - self._bulk_left[1] > BULK_STALL
            if stalled:
                self._bulk_ok = False  # bu oturumda yeniden denenmez; işlemcide sürer
            if stalled or not left:
                self._load()
        elif (
            left >= BULK_MIN
            and self._bulk_ok
            and not self.settings["remote_on"]
            and library["phase"] != "indexing"
            and self.chat.state == self.embed.state == "ready"
            and now - self._active > BULK_IDLE
            and self.config()["embed_bulk"]
        ):
            self._start_bulk(left)

    def _start_bulk(self, left: int) -> None:
        if not self._answering.acquire(blocking=False):
            return
        try:
            with self._loading:
                if self._closed:
                    return
                exe, env = self.runtime.command()
                cfg = self.config()
                model = self.models.get(cfg["embed_model"])
                self._running.clear()
                self.library.connect("", "", "")
                self.chat.stop()
                self.chat.state = "resting"
                self._bulk_left = (left, time.monotonic())
                self.embed.start(exe, env, llama.embed_args(model["path"], {**cfg, "embed_device": "gpu"}))
                self.library.connect(self.embed.url, self.embed.key, model["name"], True)
                return
        except (llama.ServerError, OSError):
            if self._wanted:  # kullanıcı modeli çıkardıysa deneme başarısız sayılmaz
                self._bulk_ok = False
        finally:
            self._answering.release()
        self._load()

    def _end_bulk(self) -> None:
        if self.chat.state == "resting":
            self._load()

    def wake(self) -> None:
        """Kullanıcı yazmaya başladı: dinlenen model, soru gelene kadar açılmış olsun."""
        self._active = time.monotonic()
        if self.chat.state == "resting":
            self.load()

    def close_servers(self) -> None:
        self._running.clear()
        self.library.connect("", "", "")
        self.local.stop()
        self.remote.stop()
        self.embed.stop()

    # -- sohbet ------------------------------------------------------------------

    @contextmanager
    def _talking(self) -> Iterator[None]:
        """Model tek bir işe ayrılır; hazır değilse nedeni Busy ile bildirilir."""
        while not self._answering.acquire(timeout=0.1):  # modeller yer değiştiriyorsa bitmesi beklenir
            if self._writing:
                raise Busy("Bir cevap hâlâ yazılıyor.")
        self._writing = True
        try:
            self.library.hold.set()
            if not self._wanted:
                raise Busy("Model yüklü değil. Önce modeli yükleyin.")
            self._end_bulk()
            if self.chat.state != "ready" or not self.chat.alive():
                if self.chat.proc and not self.chat.alive():  # sunucu kendiliğinden kapanmış
                    self._running.pop("chat", None)
                    self.load()
                    raise Busy("Model kapanmış, yeniden açılıyor. Birazdan tekrar deneyin.")
                raise Busy(self.chat.error or "Model henüz hazır değil.")
            self._stop.clear()
            yield
        finally:
            self._active = time.monotonic()
            self.library.hold.clear()
            self.library.wake()
            self._writing = False
            self._answering.release()

    def _agent(self, docs: list[str]) -> Agent:
        model = self.remote.model if self.settings["remote_on"] else self.config()["chat_model"]
        return Agent(self.chat, self.library, self.settings, self.ctx, docs, self.store, model)

    def make_cards(self, docs: list[str], count: int, deck_id: int | None = None) -> Iterator[dict]:
        """Belgelerden bilgi kartı hazırlar; kartlar çıktıkça kaydedilir. deck_id verilirse o desteye eklenir."""
        with self._talking():
            deck = self.store.deck(deck_id) if deck_id else {"docs": docs, "cards": []}
            if not deck["docs"]:
                raise ValueError("Önce belge seçin.")
            made = 0
            try:
                for event in self._agent(deck["docs"]).cards(count, deck["cards"], self._stop):
                    if event["type"] == "card":
                        if not deck_id:
                            more = f" ve {len(docs) - 1} belge" if len(docs) > 1 else ""
                            deck_id = self.store.add_deck(Path(docs[0]).stem + more, docs)
                        self.store.add_card(deck_id, event["question"], event["answer"], event["source"])
                        made += 1
                    else:
                        yield event
                if not made and not self._stop.is_set():
                    yield {"type": "error", "text": "Bu belgeden yeni kart çıkaramadım."}
            except Exception as e:  # ağ, model ya da kütüphane hatası: çıkan kartlar kalır, neden gösterilir
                yield {"type": "error", "text": explain(e)}
            if deck_id:
                yield {"type": "deck", "id": deck_id, "made": made}

    def answer(self, chat_id: int, text: str, again: bool = False) -> Iterator[dict]:
        """Mesajı kaydeder, cevabı olay olay üretir ve sonunda onu da kaydeder. again: son sorunun ve cevabının yerine
        geçer; text boşsa soru aynı kalır."""
        with self._talking():
            if again:  # model hazır değilse son mesaj silinmemiş olsun diye burada
                text = text or self.store.last_question(chat_id)
                self.store.drop_last_answer(chat_id)
            if not text:
                raise Busy("Boş mesaj gönderilemez.")
            turns, sources = self.store.history(chat_id)
            before = {s["n"] for s in sources}
            self.store.add(chat_id, "user", text)
            plain = self.store.is_plain(chat_id)
            docs = [] if plain else self.store.docs(chat_id)
            agent = self._agent(docs)
            steps: dict[str, dict] = {}
            if plain:
                events = agent.run_plain(turns, text, self._stop)
            elif docs and wants_summary(text):
                events = agent.summarize(text, sources, self._stop)
            else:
                events = agent.run(turns, text, sources, self._stop)
            try:
                for event in events:
                    if event["type"] == "tool":
                        steps[event["id"]] = {k: event[k] for k in ("name", "args")}
                    elif event["type"] == "tool_result":
                        steps[event["id"]].update(sources=event["sources"], error=event["error"])
                        used = [s for s in sources if s["n"] in event["sources"]]
                        event = {**event, "sources": used}
                    elif event["type"] == "done":
                        shown = {n for s in steps.values() for n in s.get("sources", [])}
                        data = {
                            "reasoning": event["reasoning"],
                            "steps": list(steps.values()),
                            "sources": [s for s in sources if s["n"] in shown or s["n"] not in before],
                            "trace": event["trace"],
                        }
                        self.store.add(chat_id, "assistant", event["content"], data)
                        event = {k: event[k] for k in ("type", "content")}
                    yield event
            except Exception as e:  # ağ, model ya da kütüphane hatası: sohbet açık kalsın, neden gösterilsin
                message = explain(e)
                self.store.add(chat_id, "assistant", "", {"error": message, "steps": list(steps.values())})
                yield {"type": "error", "text": message}

    def stop_answer(self) -> None:
        self._stop.set()

    def restore(self, path: Path) -> None:
        """Sohbetleri ve kartları yedekten geri yükler; şimdikiler veri klasöründe "chats-onceki.sqlite" olarak kalır."""
        if not self._answering.acquire(blocking=False):
            raise Busy("Önce süren cevabın bitmesini bekleyin.")
        try:
            self.store.restore(path, home() / "chats-onceki.sqlite")
        finally:
            self._answering.release()

    # -- durum -------------------------------------------------------------------

    def state(self) -> dict:
        cfg = self.config()
        return {
            "settings": self.settings.data,
            "config": cfg,
            "hardware": self.hw.info(),
            "jobs": self.jobs.info(),
            "models": [{k: v for k, v in m.items() if k not in ("url", "sha256")} for m in self.models.all()],
            "runtime": {"active": self.runtime.active(), "installed": self.runtime.installed()},
            "chat": {"state": self.chat.state, "error": self.chat.error, "ctx": self.ctx, "notice": self.notice},
            "remote": {"model": self.remote.model, "models": self.remote.models, "key": remote.has_key()},
            "embed": {"state": self.embed.state, "error": self.embed.error},
            "library": self.library.status(),
            "cards_due": self.store.cards_due(),
            "update": self.updates.info(),
            "models_dir": str(self.settings.models_dir()),
            "runtime_dir": str(self.runtime.root),
        }

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        self.jobs.stop_all()
        self.library.close()
        self.local.stop()
        self.embed.stop()
