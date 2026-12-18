from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import fake_llama
import pytest
from starlette.testclient import TestClient

from bilge_kagan import api, remote
from bilge_kagan.engine import Engine

KEY = "sk-deneme-123"


class OpenAI(BaseHTTPRequestHandler):
    """Anahtar isteyen, yalnızca standart alanları bilen sunucu."""

    key = KEY
    models = ["birinci", "ikinci"]

    def log_message(self, *args):
        pass

    def _json(self, data, code=200):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _refused(self):
        self.server.keys.append(self.headers.get("Authorization"))
        if self.key and self.headers.get("Authorization") != f"Bearer {self.key}":
            self._json({"error": {"message": "anahtar yanlış"}}, 401)
            return True
        return False

    def do_GET(self):
        if self._refused():
            return
        if self.path == "/v1/models":
            return self._json({"data": [{"id": m, "max_model_len": 16384} for m in self.models]})
        self._json({}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self._refused():
            return
        self.server.bodies.append(body)
        self.send_response(200)
        self.end_headers()
        for delta in ({"reasoning": "Düşündüm."}, {"content": "Dış sunucudan merhaba."}):
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def serve():
    servers = []

    def start(**attributes):
        server = ThreadingHTTPServer(("127.0.0.1", 0), type("H", (OpenAI,), attributes))
        server.bodies, server.keys = [], []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def engine(home, tmp_path, monkeypatch):
    fake_llama.install(monkeypatch.setattr)
    fake_llama.prepare(home, tmp_path / "library")
    e = Engine()
    yield e
    e.close()
    if e.library.lib:
        e.library._thread.join(5)
        e.library.lib.conn.close()


@pytest.fixture
def client(engine):
    c = TestClient(api.create(engine, "anahtar"), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    return c


def settle(engine, state):
    end = time.monotonic() + 15
    while engine.chat.state != state or engine._loading.locked():
        assert time.monotonic() < end, (engine.chat.state, engine.chat.error)
        time.sleep(0.02)


def ask(client, **body):
    return [json.loads(line) for line in client.post("/api/ask", json=body).text.splitlines()]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("127.0.0.1:8080", "http://127.0.0.1:8080"),
        (" 127.0.0.1 8080 ", "http://127.0.0.1:8080"),
        ("http://localhost:8000/v1/", "http://localhost:8000"),
        ("https://ornek.com/api/v1", "https://ornek.com/api"),
    ],
)
def test_address(text, expected):
    assert remote.address(text) == expected


@pytest.mark.parametrize("text", ["", "127.0.0.1:abc", "127.0.0.1:99999", "ftp://x", "http://a:b@x", "bir iki üç"])
def test_bad_address(text):
    with pytest.raises(ValueError, match="Adres geçersiz"):
        remote.address(text)


def test_chat_with_an_external_server(client, engine, serve, home):
    server = serve()
    url = f"127.0.0.1:{server.server_port}"
    assert client.post("/api/remote", json={"url": url, "key": KEY}).status_code == 200
    settle(engine, "ready")
    assert engine.ctx == 16384 and not engine.local.alive()

    events = ask(client, text="Entropi nedir?")
    assert events[-1]["content"] == "Dış sunucudan merhaba."
    assert "Düşündüm." in "".join(e["text"] for e in events if e["type"] == "reasoning")
    body = server.bodies[0]
    assert body["model"] == "birinci" and body["tools"] and set(body) <= {"model", *remote.FIELDS}
    assert not any("reasoning_content" in m for m in body["messages"])

    ask(client, text="selam", plain=True)
    assert set(server.bodies[-1]) == {"model", "messages", "stream", "max_tokens"}

    client.post("/api/settings", json={"remote_model": "ikinci", "remote_ctx": 4096})
    settle(engine, "ready")
    assert engine.remote.model == "ikinci" and engine.ctx == 4096

    # anahtar ne arayüze döner ne de düz metin olarak yazılır
    state = client.get("/api/state")
    assert state.json()["remote"]["key"] is True and KEY not in state.text
    assert not [p for p in home.rglob("*") if p.is_file() and KEY.encode() in p.read_bytes()]

    client.post("/api/remote/off")
    assert engine.chat is engine.local and engine.chat.state == "stopped"


def test_key_is_not_sent_to_another_address(client, engine, serve):
    first, second = serve(), serve(key="")
    client.post("/api/remote", json={"url": f"127.0.0.1:{first.server_port}", "key": KEY})
    settle(engine, "ready")
    client.post("/api/remote", json={"url": f"127.0.0.1:{first.server_port}"})  # aynı adres: anahtar kalır
    settle(engine, "ready")
    client.post("/api/remote", json={"url": f"127.0.0.1:{second.server_port}"})
    settle(engine, "ready")
    assert second.keys and set(second.keys) == {None} and not remote.has_key()


def test_connection_errors_are_explained(client, engine, serve):
    server = serve()
    url = f"127.0.0.1:{server.server_port}"
    client.post("/api/remote", json={"url": url})
    settle(engine, "error")
    assert "API anahtarı istiyor" in engine.chat.error
    client.post("/api/remote", json={"url": url, "key": "sk-yanlis"})
    settle(engine, "error")
    assert "kabul etmedi" in engine.chat.error
    assert "kabul etmedi" in ask(client, text="selam")[-1]["text"]
    client.post("/api/remote", json={"url": "127.0.0.1:9"})
    settle(engine, "error")
    assert "bağlanılamadı" in engine.chat.error
    assert client.post("/api/remote", json={"url": "??"}).status_code == 400


def test_setup_can_be_skipped_for_an_external_server(home, tmp_path, serve):
    """Hiçbir şey indirilmeden uygulama açılır ve dış sunucuyla sohbet edilir."""
    e = Engine()
    c = TestClient(api.create(e, "anahtar"), base_url="http://127.0.0.1")
    c.get("/?token=anahtar")
    assert c.post("/api/setup/skip").status_code == 200
    state = c.get("/api/state").json()
    assert state["settings"]["setup_done"] and not state["jobs"] and not state["runtime"]["active"]
    c.post("/api/load")
    settle(e, "error")
    assert "kurulu değil" in e.chat.error

    c.post("/api/remote", json={"url": f"127.0.0.1:{serve(key='').server_port}"})
    settle(e, "ready")
    assert ask(c, text="selam")[-1]["content"] == "Dış sunucudan merhaba."
    e.close()
    e.library._thread.join(5)
    e.library.lib.conn.close()


def test_choosing_a_local_model_leaves_the_server(client, engine, serve):
    server = serve(key="")
    client.post("/api/remote", json={"url": f"127.0.0.1:{server.server_port}"})
    settle(engine, "ready")
    client.post(f"/api/models/{engine.config()['chat_model']}/use")
    settle(engine, "ready")
    assert engine.chat is engine.local and engine.remote.state == "stopped"
