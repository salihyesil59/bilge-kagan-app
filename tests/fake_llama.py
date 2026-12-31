"""Süreç başlatmadan llama.Server yerine geçen sunucu: API testleri ve modelsiz arayüz denemesi için.

Arayüzü modelsiz açmak (gerçek ayarlara ve kütüphaneye dokunmaz; --kurulum ilk açılış ekranını gösterir):

    python tests/fake_llama.py [--kurulum]
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from local_library.servers.common import HashEmbedder

from bilge_kagan import llama

ANSWER = r"""Termodinamiğin **ikinci yasası**, yalıtılmış bir sistemin entropisinin azalmayacağını söyler [1].

Tersinir bir süreçte $dS = \frac{\delta Q}{T}$ olur ve en iyi verim Carnot verimidir:

$$\eta = 1 - \frac{T_s}{T_h}$$

| Süreç | Entropi |
|---|---|
| Tersinir | değişmez |
| Tersinmez | artar |

```python
print(1 - 300 / 600)  # 0.5
```
"""


def make_cards(asked: str) -> str:
    """Metnin cümlelerinden kart: ilk üç kelime sorulur, cevap cümlenin kendisidir."""
    text = " ".join(asked.split("---")[0].replace("#", "").split())
    found = [s for s in re.findall(r"[^.?!]+[.!]", text) if len(s.split()) > 3]
    return "\n\n".join(f"S: {' '.join(s.split()[:3])}?\nC: {s.strip()}" for s in found[:5])


class Handler(BaseHTTPRequestHandler):
    delay = 0.0

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/tokenize":
            return self._json({"tokens": [0] * (len(body["content"]) // 3)})
        if self.path == "/v1/embeddings":
            texts = [re.sub(r"^Yönerge:.*\nSorgu: ", "", t) for t in body["input"]]
            vectors = HashEmbedder(2048).embed(texts)
            time.sleep(self.delay)
            return self._json({"data": [{"index": i, "embedding": v.tolist()} for i, v in enumerate(vectors)]})
        self.send_response(200)
        asked = body["messages"][1]["content"] if len(body["messages"]) > 1 else ""

        answer = make_cards(asked) if "çalışma kartı" in asked else ANSWER
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for key, text in (
            ("reasoning_content", "Kullanıcı entropiyi soruyor. Kaynakta tanım var. " * 3),
            ("content", answer),
        ):
            for part in re.findall(r"\s*\S+", text):
                self._event({"delta": {key: part}})
                time.sleep(self.delay)
        self._event({"delta": {}, "finish_reason": "stop"})
        self.wfile.write(b"data: [DONE]\n\n")

    def _event(self, choice):
        self.wfile.write(f"data: {json.dumps({'choices': [choice]})}\n\n".encode())

    def _json(self, data):
        raw = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def install(patch, delay: float = 0.0) -> None:
    """patch(nesne, ad, değer): pytest'te monkeypatch.setattr, elle çalıştırırken setattr."""

    def start(self, exe, env, args):
        self.stop()
        handler = type("H", (Handler,), {"delay": delay})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.http.daemon_threads = True
        self.port, self.state, self.error = self.http.server_port, "ready", ""
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def stop(self):
        if http := self.__dict__.pop("http", None):
            http.shutdown()
            http.server_close()
        self.state = "stopped"

    patch(llama.Server, "start", start)
    patch(llama.Server, "stop", stop)
    patch(llama.Server, "alive", lambda self: "http" in self.__dict__)


def prepare(home: Path, library: Path, setup_done: bool = True) -> None:
    """Kurulumu bitmiş gibi duran bir veri klasörü (model dosyaları boş)."""
    from bilge_kagan.models import catalog

    runtime = home / "llama" / "b13435-cpu"
    for folder in (runtime, home / "models", library):
        folder.mkdir(parents=True, exist_ok=True)
    (runtime / "llama-server.exe").write_bytes(b"")
    (runtime / "install.json").write_text(
        json.dumps({"tag": "b13435", "backend": "cpu", "name": "CPU", "cudart": ""}), encoding="utf-8"
    )
    for m in catalog()["models"]:
        if m["quant"] in ("IQ4_XS", "IQ3_XXS") or m["id"].endswith("embedding-1B-Q8_0"):
            (home / "models" / m["file"]).write_bytes(b"")
    settings = {
        "setup_done": setup_done,
        "backend": "cpu",
        "runtime": "b13435-cpu" if setup_done else "",
        "library_dir": str(library),
    }
    (home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")


if __name__ == "__main__":
    root = Path(tempfile.mkdtemp(prefix="bilge-kagan-"))
    os.environ["BILGE_KAGAN_HOME"] = str(root / "home")
    prepare(root / "home", root / "kutuphane", "--kurulum" not in sys.argv)
    (root / "kutuphane" / "termodinamik.md").write_text(
        "# Termodinamik\n\nEntropi nedir? Entropi, bir sistemin düzensizliğinin ölçüsüdür. İkinci yasaya göre "
        "yalıtılmış bir sistemde entropi azalmaz.\n",
        encoding="utf-8",
    )
    install(setattr, delay=0.02)
    from bilge_kagan.app import main

    sys.argv = ["bilge-kagan", "--no-window", "--port", "8765"]
    os.environ["BILGE_KAGAN_TOKEN"] = "deneme"
    main()
