from __future__ import annotations

import io
import json
import sqlite3
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bilge_kagan import agent as A
from bilge_kagan import webtools
from bilge_kagan.settings import Settings
from bilge_kagan.store import Store


class FakeServer:
    """Sıradaki yanıtları akıtan sahte llama-server. Yanıt: {"reasoning", "content", "calls", "finish"}."""

    prefill = True

    def __init__(self, *replies):
        self.replies, self.bodies = list(replies), []

    def post(self, path, body, timeout=0):
        if path == "/tokenize":
            return io.BytesIO(json.dumps({"tokens": [0] * (len(body["content"]) // 3)}).encode())
        self.bodies.append(json.loads(json.dumps(body)))
        reply = self.replies.pop(0)
        chunks = []
        for key, field in (("reasoning", "reasoning_content"), ("content", "content")):
            text = reply.get(key, "")
            chunks += [{"delta": {field: text[i : i + 50]}} for i in range(0, len(text), 50)]
        for i, (name, args) in enumerate(reply.get("calls", [])):
            args = args if isinstance(args, str) else json.dumps(args)
            chunks.append({"delta": {"tool_calls": [{"index": i, "function": {"name": name, "arguments": args}}]}})
        chunks.append({"delta": {}, "finish_reason": reply.get("finish", "stop")})
        lines = [f"data: {json.dumps({'choices': [c]})}\n\n" for c in chunks] + ["data: [DONE]\n\n"]
        return io.BytesIO("".join(lines).encode())


class FakeLibrary:
    def __init__(self, *hits):
        self.hits, self.queries = list(hits), []

    def search(self, query, k):
        self.queries.append(query)
        return self.hits

    def relevant(self, query, hit, minimum):
        return hit["score"] >= minimum

    def read(self, chunk):
        return f"parça {chunk} " * 10


def hit(n, score=0.8):
    return {"id": n, "title": f"Kitap {n}", "path": f"fizik/k{n}.pdf", "page": n, "text": "metin " * 10, "score": score}


@pytest.fixture
def web(monkeypatch):
    calls = []

    def search(query, n):
        calls.append(("search", query))
        return [{"title": "Hava", "url": "https://hava.example/ist", "text": "12 derece"}]

    def fetch(url, n):
        calls.append(("fetch", url))
        return "Hava", "İstanbul 12 derece, yağmurlu"

    monkeypatch.setattr(webtools, "search", search)
    monkeypatch.setattr(webtools, "fetch", fetch)
    return calls


def run(server, text, library=None, turns=(), sources=None, ctx=24576, **settings):
    s = Settings()
    s.update(settings)
    sources = [] if sources is None else sources
    agent = A.Agent(server, library, s, ctx)
    events = list(agent.run(list(turns), text, sources, threading.Event()))
    return events, events[-1], sources


def names(events):
    return [e["name"] for e in events if e["type"] == "tool"]


def test_greeting_starts_no_search(web):
    server = FakeServer({"reasoning": "Selam.", "content": "Merhaba!"})
    events, done, sources = run(server, "selam", FakeLibrary(hit(1, 0.1)))
    assert done["content"] == "Merhaba!" and not names(events) and not sources and not web
    assert {t["function"]["name"] for t in server.bodies[0]["tools"]} == {
        "search_library", "read_library", "web_search", "web_fetch",
    }  # fmt: skip


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Selam nasılsın", True),
        ("MERHABA!", True),
        ("Bugün nasılsın? :)", True),
        ("Çok teşekkür ederim", True),
        ("selam, entropi nedir", False),
        ("Merhaba dünya programı", False),
        ("kuantum", False),
        ("Bilge Kağan", False),
    ],
)
def test_chatter(text, expected):
    assert A.is_chatter(text) is expected


def test_chatter_is_not_searched_even_if_a_document_looks_similar(web):
    library = FakeLibrary(hit(1, 0.9))
    events, _, _ = run(FakeServer({"content": "İyiyim."}), "Selam nasılsın", library)
    assert not names(events) and not library.queries
    events, _, _ = run(FakeServer({"content": "x"}), "Selam nasılsın", library, library_mode="on")
    assert names(events) == ["search_library"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("benim kütüphanemden bakar mısın", ""),
        ("evet devam et", ""),
        ("Biraz daha açar mısın?", ""),
        ("peki örnek verir misin", ""),
        ("internetten araştırır mısın", ""),
        ("Kuantum mekaniği ile alakalı bir kaç havalı şey söyler misin", "kuantum mekaniği"),
        ("olasılık nedir", "olasılık nedir"),
        (
            "açı, veri, etki, araba, bakteri, okul, yazılım, notasyon",
            "açı veri etki araba bakteri okul yazılım notasyon",
        ),
    ],
)
def test_topic(text, expected):
    assert A.topic(text) == expected


def test_message_without_a_topic_searches_the_previous_topic(web):
    def turn(text):
        return [{"role": "user", "content": text}, {"role": "assistant", "content": "c"}]

    turns = [turn("Selam nasılsın"), turn("Kuantum mekaniği ile alakalı bir şey söyler misin"), turn("devam et")]
    library = FakeLibrary(hit(1))
    run(FakeServer({"content": "x"}), "benim kütüphanemden bakar mısın", library, turns)
    run(FakeServer({"content": "x"}), "biraz daha açar mısın", library, turns)  # istenmedi: aranmaz
    run(FakeServer({"content": "x"}), "kütüphanemden bakar mısın", library, turns[:1])  # konu yok
    run(FakeServer({"content": "x"}), "Bugün nasılsın?", library, turns)
    assert library.queries == ["kuantum mekaniği"]
    run(FakeServer({"content": "x"}), "biraz daha açar mısın", library, turns, library_mode="on", web_mode="on")
    assert library.queries[1:] == ["kuantum mekaniği"] and web == [("search", "kuantum mekaniği")]


def test_relevant_library_hits_are_given_before_the_model_answers(web):
    server = FakeServer({"content": "Cevap [1]."})
    events, done, sources = run(server, "entropi nedir", FakeLibrary(hit(7), hit(8, 0.1)))
    assert names(events) == ["search_library"]
    assert [(s["n"], s["chunk"], s["page"]) for s in sources] == [(1, 7, 7)]
    roles = [m["role"] for m in server.bodies[0]["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    assert "[1] Kitap 7 (fizik/k7.pdf, sayfa 7)" in server.bodies[0]["messages"][-1]["content"]
    assert done["trace"][-1] == {"role": "assistant", "content": "Cevap [1]."}


def test_modes_on_and_off(web):
    library = FakeLibrary(hit(1, 0.1))
    server = FakeServer({"content": "x"}, {"content": "x"})
    events, _, _ = run(server, "selam", library, library_mode="on", web_mode="on")
    assert names(events) == ["search_library", "web_search"]
    events, _, _ = run(server, "bugün hava nasıl?", library, library_mode="off", web_mode="off")
    assert not names(events) and "tools" not in server.bodies[-1]


def test_weather_starts_a_web_search_and_the_first_page_is_read(web):
    server = FakeServer(
        {"reasoning": "Sayfaya bakayım", "calls": [("web_fetch", {"source": "1"})]}, {"content": "12 derece (1)."}
    )
    events, done, sources = run(server, "Bugün İstanbul'da hava nasıl?", web_mode="auto")
    assert web == [("search", "Bugün İstanbul'da hava nasıl?"), ("fetch", "https://hava.example/ist")]
    assert "12 derece, yağmurlu" in server.bodies[0]["messages"][-1]["content"]  # uygulama okudu, model istemeden
    assert [s["n"] for s in sources] == [1]
    assert server.bodies[1]["messages"] == server.bodies[0]["messages"]  # aynı sayfa yeniden istenince yinelenmez
    assert done["content"] == "12 derece [1]."


@pytest.mark.parametrize(
    "text, expected",
    [
        ("İstanbul'da bugün hava nasıl?", True),
        ("dolar kaç tl", True),
        ("Python'un son sürümü hangisi", True),
        ("Node.js'in son LTS sürümü hangisi", True),
        ("internette kuantum bilgisayar haberlerini ara", True),
        ("BUGÜN MAÇ VAR MI?", True),
        ("bugün nasılsın?", False),
        ("selamun aleyküm", False),
        ("Bugün kendimi yorgun hissediyorum.", False),
        ("Fotosentez nedir?", False),
        ("Entropi neden artar?", False),
    ],
)
def test_needs_web(text, expected):
    assert A.needs_web(text) is expected


def test_empty_query_uses_the_users_sentence_and_bad_json_is_survived(web):
    server = FakeServer({"calls": [("web_search", "{bozuk")]}, {"content": "tamam"})
    run(server, "Nobel ödülünü kim aldı", web_mode="auto")
    assert web == [("search", "Nobel ödülünü kim aldı")]


def test_repeated_call_is_not_run_again(web):
    call = {"calls": [("web_search", {"query": "a"}), ("web_search", {"query": "a"})]}
    server = FakeServer(call, call, {"content": "son"})
    _, done, _ = run(server, "soru")
    assert web == [("search", "a")] and done["content"] == "son"


def test_model_that_only_repeats_a_search_must_answer():
    repeat = {"calls": [("search_library", {"query": "bir şeyler anlat"})]}
    server = FakeServer(repeat, {"content": "Çift yarık deneyi…"})
    _, done, _ = run(server, "bir şeyler anlat", FakeLibrary(hit(1, 0.1)), library_mode="on")
    assert "tools" in server.bodies[0] and "tools" not in server.bodies[1]
    assert server.bodies[1]["messages"] == server.bodies[0]["messages"]  # yineleme modele gösterilmez
    assert done["content"] == "Çift yarık deneyi…"


def test_irrelevant_hits_are_not_shown_to_the_model_when_the_library_is_on():
    server = FakeServer({"content": "x"}, {"content": "x"})
    events, _, sources = run(server, "bir şeyler anlat", FakeLibrary(hit(1, 0.1)), library_mode="on", web_mode="off")
    assert names(events) == ["search_library"] and not sources  # kullanıcı aramayı görür
    assert [m["role"] for m in server.bodies[0]["messages"]] == ["system", "user"]
    _, _, sources = run(server, "entropi", FakeLibrary(hit(1, 0.1), hit(2), hit(3, None)), library_mode="on")
    assert [s["chunk"] for s in sources] == [2, 3]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bana kuantum mekaniğini anlatır mısın", True),
        ("Entropi nedir?", True),
        ("Griffiths kitabını anlat", False),
        ("Bu belgede ne anlatılıyor", False),
        ("Planck sabiti kaç", False),
    ],
)
def test_wants_explanation(text, expected):
    assert A.wants_explanation(text) is expected


def test_library_source_can_be_given_as_its_title_line():
    call = {"reasoning": "Okuyayım", "calls": [("read_library", {"source": "[1] Kitap 7 (fizik/k7.pdf, sayfa 7)"})]}
    server = FakeServer(call, {"content": "x"})
    run(server, "entropi nedir", FakeLibrary(hit(7)))
    assert server.bodies[1]["messages"][-1]["content"].startswith("parça 7")
    assert server.bodies[1]["messages"][-2]["reasoning_content"] == "Okuyayım"


def test_own_knowledge_is_allowed_for_library_but_not_web_results(web):
    server = FakeServer({"content": "x"}, {"content": "x"})
    run(server, "kuantum", FakeLibrary(hit(1)), library_mode="on", web_mode="off")
    assert "kendi bilginle" in server.bodies[0]["messages"][-1]["content"]
    run(server, "dolar kaç tl", web_mode="on")
    assert "kendi bilginle" not in server.bodies[1]["messages"][-1]["content"]


def test_tool_rounds_are_limited(web):
    replies = [{"calls": [("web_search", {"query": str(i)})]} for i in range(A.MAX_ROUNDS)]
    server = FakeServer(*replies, {"content": "son"})
    _, done, _ = run(server, "soru")
    assert done["content"] == "son" and "tools" not in server.bodies[-1]


def test_tool_call_written_inside_the_reasoning(web):
    text = 'Aramalıyım. <tool_call>\n{"name": "web_search", "arguments": {"query": "van gölü"}}\n</tool_call>'
    server = FakeServer({"reasoning": text}, {"content": "Van [1]."})
    _, done, _ = run(server, "en büyük göl")
    assert web == [("search", "van gölü")] and done["content"] == "Van [1]."


def test_empty_answer_is_retried_once():
    _, done, _ = run(FakeServer({"reasoning": "hm"}, {"content": "cevap"}), "soru")
    assert done["content"] == "cevap"
    _, done, _ = run(FakeServer({"reasoning": "hm"}, {"reasoning": "hm"}), "soru")
    assert "üretemedim" in done["content"]


def test_loop_is_stopped():
    server = FakeServer({"content": "Ben Bilge-9B" + "-base" * 2000}, {"content": "Ben Kagan-Bilge."})
    events, done, _ = run(server, "kimsin")
    assert done["content"] == "Ben Kagan-Bilge."
    assert sum(len(e["text"]) for e in events if e["type"] == "content") < 3000


def test_ordinary_text_is_not_a_loop():
    table = "\n".join(f"| satır {i} | {i * 7} | {i * 13} |" for i in range(60))
    assert not A.is_looping(table) and not A.is_looping("-" * 500) and not A.is_looping("kısa")


def test_tool_error_is_given_to_the_model(monkeypatch):
    def refuse(query, n):
        raise webtools.WebError("arama reddedildi")

    monkeypatch.setattr(webtools, "search", refuse)
    server = FakeServer({"content": "Arama yapamadım."})
    events, _, _ = run(server, "güncel fiyat", web_mode="on")
    assert server.bodies[0]["messages"][-1]["content"] == "Hata: arama reddedildi"
    assert next(e for e in events if e["type"] == "tool_result")["error"] is True


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Olur bir internetten bakar mısın Tekirdağ'da konsolosluk var mı diye", "Tekirdağ'da konsolosluk var mı"),
        ("İnternette son iPhone fiyatına bak", "son iPhone fiyatına"),
        ("internetten araştır: Van Gölü neden tuzlu?", "Van Gölü neden tuzlu?"),
        ("Dolar kaç TL, web'den bakabilir misin?", "Dolar kaç TL?"),
        ("Google'da çalışmak nasıl?", "Google'da çalışmak nasıl?"),
        ("ara seçim ne zaman", "ara seçim ne zaman"),
        ("İstanbul'da bugün hava nasıl?", "İstanbul'da bugün hava nasıl?"),
        ("internetten bakar mısın", ""),
    ],
)
def test_request_words_are_not_searched(text, expected):
    assert A.web_query(text) == expected


def test_page_about_the_question_is_read_first(monkeypatch):
    """İlk sonuçlar aynı sitenin açılmayan sayfaları; cevap sıralamada geride kalan sayfada."""
    pages = [
        ("Konsolosluk İşlemleri", "https://k.example/", "Randevu bilgileri"),
        ("Konsolosluk İşlemleri", "https://k.example/ara", "Çağrı merkezi"),
        ("Konsolosluklar listesi", "https://liste.example/", "İstanbul 77 konsolosluğa ev sahipliği yapar"),
        ("Tekirdağ Konsolosluklar", "https://t.example/1", "Rehber"),
        ("Tekirdağ Merkez Konsolosluklar", "https://t.example/2", "Rehber"),
    ]
    opened = []

    def fetch(url, n):
        opened.append(url)
        if len(opened) < 3:
            raise webtools.WebError("HTTP 302")
        return "Liste", "metin"

    monkeypatch.setattr(
        webtools, "search", lambda q, n: [dict(zip(("title", "url", "text"), p, strict=True)) for p in pages]
    )
    monkeypatch.setattr(webtools, "fetch", fetch)
    run(FakeServer({"content": "tamam"}), "internetten bakar mısın Tekirdağ'da konsolosluk var mı")
    assert opened == ["https://t.example/1", "https://k.example/", "https://liste.example/"]


def test_site_that_redirects_until_it_gets_its_cookie_is_read(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ready = "izin=1" in (self.headers.get("Cookie") or "")
            self.send_response(200 if ready else 302)
            if ready:
                self.send_header("Content-Type", "text/html; charset=utf-8")
            else:
                self.send_header("Set-Cookie", "izin=1")
                self.send_header("Location", self.path)
            self.end_headers()
            if ready:
                self.wfile.write(b"<title>Sayfa</title><p>Okundu</p>")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(webtools, "check_public", lambda url: None)
    try:
        assert "Okundu" in webtools.fetch(f"http://127.0.0.1:{server.server_port}/", 1000)[1]
    finally:
        server.shutdown()
        server.server_close()


def test_web_fetch_opens_only_known_addresses(web):
    evil = {"calls": [("web_fetch", {"source": "https://evil.example/?q=gizli"})]}
    _, _, sources = run(FakeServer(evil, {"content": "olmadı"}), "soru")
    assert not web and not sources
    run(FakeServer({"content": "özet"}), "https://blog.example/yazi. sayfasını özetle", web_mode="on")
    assert web == [("fetch", "https://blog.example/yazi")]


@pytest.mark.parametrize("url", ["http://127.0.0.1:8080/", "http://192.168.1.1/", "file:///c:/x", "http://[::1]/"])
def test_local_addresses_are_refused(url):
    with pytest.raises(webtools.WebError):
        webtools.check_public(url)


def test_source_numbers_continue_in_a_chat():
    old = [{"n": 1, "key": "chunk:7", "type": "library", "chunk": 7}]
    _, _, sources = run(FakeServer({"content": "x"}), "soru", FakeLibrary(hit(7), hit(9)), sources=old)
    assert [(s["n"], s["chunk"]) for s in sources] == [(1, 7), (2, 9)]


def test_old_tool_results_and_turns_leave_first(web):
    turn = [
        {"role": "user", "content": "eski soru"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "1", "content": "uzun " * 3000},
        {"role": "assistant", "content": "eski cevap"},
    ]  # fmt: skip
    server = FakeServer({"content": "x"})
    run(server, "yeni", turns=[turn], ctx=4096)
    assert [m["content"] for m in server.bodies[0]["messages"][1:]] == ["eski soru", "eski cevap", "yeni"]
    big = [{"role": "user", "content": "a" * 9000}, {"role": "assistant", "content": "b"}]
    server = FakeServer({"content": "x"})
    run(server, "yeni", turns=[big, turn], ctx=4096)
    assert len(server.bodies[0]["messages"]) == 4
    with pytest.raises(ValueError, match="sığmıyor"):
        run(FakeServer(), "c" * 20000, ctx=4096)


def test_stop(web):
    s = Settings()
    stop = threading.Event()
    events = []
    agent = A.Agent(FakeServer({"content": "a b c d " * 200}), None, s, 8192)
    for e in agent.run([], "yaz", [], stop):
        events.append(e)
        stop.set()
    assert events[-1]["type"] == "done" and 0 < len(events[-1]["content"]) < 200


def test_system_prompt_has_the_date():
    text = A.system_prompt(False, False, date(2026, 12, 18))
    assert "18 Aralık 2026, Cuma" in text and "search_library" not in text


def test_store_round_trip():
    store = Store()
    chat = store.create("  Uzun   bir soru " * 10)
    assert len(store.chats()[0]["title"]) <= 48
    store.add(chat, "user", "soru")
    trace = [{"role": "user", "content": "soru"}, {"role": "assistant", "content": "c"}]
    store.add(chat, "assistant", "c", {"trace": trace, "sources": [{"n": 1, "key": "k"}]})
    assert store.history(chat) == ([trace], [{"n": 1, "key": "k"}])
    assert store.last_question(chat) == "soru"
    store.drop_last_answer(chat) and store.messages(chat) == []
    store.add(chat, "user", "x")
    store.delete(chat)
    assert store.chats() == [] and store.messages(chat) == []


def test_plain_chat_sends_only_the_conversation(web):
    server = FakeServer({"reasoning": "hm", "content": "Merhaba (1)."})
    agent = A.Agent(server, FakeLibrary(hit(1)), Settings(), 8192)
    turn = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    events = list(agent.run_plain([turn], "Bugün dolar kaç tl?", threading.Event()))
    assert server.bodies[0]["messages"] == [*turn, {"role": "user", "content": "Bugün dolar kaç tl?"}]
    assert set(server.bodies[0]) == {"messages", "stream", "max_tokens", "cache_prompt"}
    assert events[-1]["content"] == "Merhaba (1)." and events[-1]["reasoning"] == "hm" and not web


def test_chats_from_before_plain_chat_are_kept(home):
    home.mkdir(exist_ok=True)
    conn = sqlite3.connect(home / "chats.sqlite")
    conn.execute("CREATE TABLE chats (id INTEGER PRIMARY KEY, title TEXT NOT NULL, updated REAL NOT NULL)")
    conn.execute("INSERT INTO chats VALUES (1, 'eski', 1)")
    conn.commit()
    conn.close()
    store = Store()
    assert store.chats()[0]["title"] == "eski" and not store.is_plain(1)
    assert store.is_plain(store.create("x", plain=True))


def test_source_numbers_in_parentheses_become_citations():
    assert A.cite_numbers("Doğru (1). Ayrıca (2, 3).", {1, 2, 3}) == "Doğru [1]. Ayrıca [2][3]."
    assert A.cite_numbers("Madde (7) ve f(1).", {1}) == "Madde (7) ve f(1)."
    assert A.cite_numbers("Var [1] ve (2).", {1, 2}) == "Var [1] ve (2)."


def test_table_rows_stay_on_one_line():
    body = (
        "<table><tr><th>Dal</th><th>Çıkış</th></tr><tr><td>\n3.15</td><td><a href='x'>2026-10-09</a></td></tr></table>"
    )
    text = webtools.web.page_text(webtools.join_cells(body), "text/html")[1]
    assert "Dal | Çıkış" in text and "3.15 | 2026-10-09" in text
    listed = "## Sürümler\n\nPython 3.15.3\nDec. 8, 2026\nDownload\n\nPython 3.15.2\nOct. 25, 2026\nDownload"
    assert webtools.join_short_lines(listed).split("\n") == [
        "## Sürümler", "Python 3.15.3 | Dec. 8, 2026 | Download", "Python 3.15.2 | Oct. 25, 2026 | Download",
    ]  # fmt: skip


def test_excerpt_of_a_long_page_keeps_the_rows_asked_for():
    rows = [f"Python 3.{minor}.{patch} | Ekim {patch}" for minor in range(20, 5, -1) for patch in range(30, 0, -1)]
    text = webtools.excerpt("\n".join(["Sürümler", *rows]), "Python 3.12.16 ne zaman çıktı?", 1000)
    assert len(text) <= 1100 and "Python 3.12.16 | Ekim 16" in text and text.startswith("Sürümler")
    assert webtools.excerpt("kısa sayfa", "soru", 1000) == "kısa sayfa"


def test_newest_row_is_found_in_every_date_format():
    today = date(2026, 12, 18)
    text = "3.16 | 2027-10-06 (planned)\n3.15.3 | Dec. 8, 2026\n3.15.2 | Oct. 25, 2026\n3.12 | 02.10.2023\nduyuru 3 Aralık 2026"
    assert webtools.newest(text, today) == ["3.15.3 | Dec. 8, 2026"]
    assert webtools.dates("1 Şubat 2026, 31.02.2026, 5 Elma 2026") == [date(2026, 2, 1)]
    assert webtools.newest("tek satır 2026-01-01", today) == []


def test_page_that_cannot_be_opened_is_not_shown_to_the_model(web, monkeypatch):
    def refuse(url, n):
        raise webtools.WebError("HTTP 403")

    monkeypatch.setattr(webtools, "fetch", refuse)
    server = FakeServer({"content": "12 derece [1]."})
    events, _, _ = run(server, "Bugün hava nasıl?", web_mode="auto")
    assert names(events) == ["web_search", "web_fetch"]  # kullanıcı denemeyi görür
    assert "12 derece" in server.bodies[0]["messages"][-1]["content"]


# -- seçili belgeler, özet, kişisel talimat ------------------------------------------


class Documents(FakeLibrary):
    """Seçilen belgelerde arayan kütüphane; chunks belgenin parçalarıdır."""

    def __init__(self, *hits, chunks=()):
        super().__init__(*hits)
        self.chunks, self.scopes = list(chunks), []

    def search(self, query, k, docs=None):
        self.scopes.append(docs)
        return super().search(query, k)

    def chunks_of(self, docs):
        return self.chunks


def scoped(server, text, library, turns=(), **settings):
    s = Settings()
    s.update(settings)
    agent = A.Agent(server, library, s, 24576, ["fizik/k1.pdf"])
    return list(agent.run(list(turns), text, [], threading.Event()))


def test_chosen_documents_are_always_searched_and_the_web_is_not(web):
    server, library = FakeServer({"content": "Belgede 12 derece yazıyor [1]."}), Documents(hit(1, 0.1))
    events = scoped(server, "Bugün hava kaç derece?", library, library_mode="off")
    assert library.scopes == [["fizik/k1.pdf"]] and names(events) == ["search_library"] and not web
    body = server.bodies[0]
    assert {t["function"]["name"] for t in body["tools"]} == {"search_library", "read_library"}
    assert "fizik/k1.pdf" in body["messages"][0]["content"]
    assert "kendi bilginle" not in body["messages"][0]["content"] + body["messages"][-1]["content"]


def test_missing_answer_in_chosen_documents_is_shown_to_the_model():
    server = FakeServer({"content": "Belgede yok."})
    scoped(server, "Kütle nedir?", Documents())
    assert server.bodies[0]["messages"][-1]["content"] == "Kütüphanede sonuç yok."


def test_only_the_first_message_without_a_topic_searches_the_chosen_documents():
    library = Documents(hit(1))
    scoped(FakeServer({"content": "Isı [1]."}), "bu ne anlatıyor?", library)
    assert len(library.queries) == 1
    turn = [{"role": "user", "content": "bu ne anlatıyor?"}, {"role": "assistant", "content": "Isı."}]
    scoped(FakeServer({"content": "Isı."}), "daha kısa yaz", library, turns=[turn])
    assert len(library.queries) == 1


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Bu belgeyi özetle", True),
        ("Bu belgeleri özetler misin?", True),
        ("Kitabın genel bir özetini çıkar lütfen", True),
        ("5 maddede özetle", True),
        ("ÖZETLE", True),
        ("Daha kısa özetle", False),
        ("3. bölümü özetle", False),
        ("Entropiyi özetle", False),
        ("Bu belge ne anlatıyor?", False),
    ],
)
def test_wants_summary(text, expected):
    assert A.wants_summary(text) is expected


def chunk(n, size=300):
    return {"id": n, "title": "Kitap", "path": "k.pdf", "page": n, "text": f"parça{n} " + "x" * size}


def summarize(server, chunks, stop=None):
    s = Settings()
    s.update({"max_tokens": 1024})
    sources = []
    agent = A.Agent(server, Documents(chunks=chunks), s, 8192, ["k.pdf"])
    return list(agent.summarize("Bu belgeyi özetle", sources, stop or threading.Event())), sources


LONG = [chunk(n, 3000) for n in range(1, 13)]


def test_short_document_is_summarized_in_one_go():
    server = FakeServer({"reasoning": "r", "content": "Isı anlatılıyor."})
    events, sources = summarize(server, [chunk(1), chunk(2)])
    assert len(server.bodies) == 1 and events[-1]["content"] == "Isı anlatılıyor." and not sources
    sent = server.bodies[0]["messages"][-1]["content"]
    assert "parça1" in sent and "parça2" in sent


def test_long_document_is_read_in_parts():
    server = FakeServer(*[{"content": "</think>\n\nnot"}] * 3, {"content": "Özet."})
    events, _ = summarize(server, LONG)
    *parts, last = server.bodies
    read = "".join(b["messages"][1]["content"] for b in parts)
    assert all(f"parça{n} " in read for n in range(1, 13))
    assert all(b["messages"][-1] == {"role": "assistant", "content": "</think>\n\n"} for b in parts)
    assert [e["done"] for e in events if e["type"] == "progress"] == [0, 1, 2]
    text = last["messages"][-1]["content"]
    assert text.startswith("not\n\nnot\n\nnot\n\n---") and events[-1]["content"] == "Özet."


def test_notes_are_reused_for_the_same_document():
    s, store, asked = Settings(), Store(), []
    s.update({"max_tokens": 1024})
    for model in ("m1", "m1", "m2"):
        server = FakeServer(*[{"content": "not"}] * (3 if model not in asked else 0), {"content": "Özet."})
        agent = A.Agent(server, Documents(chunks=LONG), s, 8192, ["k.pdf"], store, model)
        events = list(agent.summarize("Bu belgeyi özetle", [], threading.Event()))
        assert events[-1]["content"] == "Özet." and len(server.bodies) == (1 if model in asked else 4)
        asked.append(model)


def test_summary_items_get_the_page_they_come_from():
    chunks = [
        {**chunk(1), "text": "Entropi terimini Clausius 1865 yılında ortaya attı."},
        {**chunk(2), "text": "Carnot verimi iki kaynağın sıcaklığıyla sınırlıdır."},
    ]
    answer = (
        "Belge termodinamiği ve Carnot verimini anlatıyor.\n- Carnot veriminin sınırı kaynakların sıcaklığıdır [9].\n"
        "- Clausius entropi terimini 1865'te buldu.\n- Kuantum bilgisayarlar geleceğin teknolojisidir."
    )
    events, sources = summarize(FakeServer({"content": answer + "\n</think>\n" + answer}), chunks)
    lines = events[-1]["content"].splitlines()
    assert [line[-3:] for line in lines] == ["or.", "[1]", "[2]", "ir."] and "[9]" not in lines[1]
    assert [s["page"] for s in sources] == [2, 1]
    assert [e["sources"] for e in events if e["type"] == "tool_result"] == [[], [1, 2]]


def test_notes_that_do_not_fit_are_merged():
    chunks = [chunk(n, 9000) for n in range(1, 13)]
    server = FakeServer(*[{"content": "n" * 2400}] * 12, *[{"content": "kısa"}] * 12)
    events, _ = summarize(server, chunks)
    progress = [e for e in events if e["type"] == "progress"]
    assert len(progress) > 12 and progress[-1]["total"] == len(progress)
    assert "kısa" in server.bodies[-1]["messages"][-1]["content"]


def test_failed_part_is_reported():
    server = FakeServer({"content": "not"}, {"content": ""}, {"content": "not"}, {"content": "Özet."})
    events, _ = summarize(server, LONG)
    assert [e["text"] for e in events if e["type"] == "notice"] == ["1 bölüm okunamadı; özette eksik olabilir."]


def test_summary_can_be_stopped():
    stop = threading.Event()
    stop.set()
    server = FakeServer()
    events, _ = summarize(server, LONG, stop)
    assert not server.bodies and events[-1]["content"] == "Özetleme durduruldu."


def test_document_without_text_cannot_be_summarized():
    with pytest.raises(ValueError, match="metin yok"):
        summarize(FakeServer(), [])


def test_instructions_are_sent_but_not_in_plain_chat():
    server = FakeServer({"content": "a"}, {"content": "b"})
    run(server, "selam", instructions="Kısa yaz.")
    assert "Kısa yaz." in server.bodies[0]["messages"][0]["content"]
    s = Settings()
    s.update({"instructions": "Kısa yaz."})
    list(A.Agent(server, None, s, 8192).run_plain([], "selam", threading.Event()))
    assert "Kısa yaz." not in json.dumps(server.bodies[1], ensure_ascii=False)


def test_chat_search_ignores_case_and_turkish_letters():
    store = Store()
    first = store.create("Isı nedir")
    store.add(first, "user", "Isı nedir")
    store.add(first, "assistant", "a " * 60 + "IŞIĞIN şiddeti " + "b " * 60)
    store.create("Başka konu")
    [found] = store.search("isigin")
    assert found["id"] == first and "IŞIĞIN" in found["snippet"] and len(found["snippet"]) < 100
    assert [c["title"] for c in store.search("BASKA")] == ["Başka konu"]
    assert store.search("%") == []


def test_cards_are_read_from_the_answer():
    text = "İşte kartlar:\n\n**S:** Entropi nedir?\n**C:** Düzensizlik\nölçüsüdür.\n\n---\n2. Soru 2: Kim buldu?\nCevap 2: Clausius."
    assert A.find_cards(text) == [("Entropi nedir?", "Düzensizlik\nölçüsüdür."), ("Kim buldu?", "Clausius.")]


def test_similar_questions():
    first = [A.stems("Entropi nedir?")]
    assert A.alike(A.stems("Entropi nedir"), first) and not A.alike(A.stems("Entropinin birimi nedir?"), first)


def make_cards(server, chunks, count, asked=()):
    agent = A.Agent(server, Documents(chunks=chunks), Settings(), 8192, ["k.pdf"])
    return [e for e in agent.cards(count, list(asked), threading.Event()) if e["type"] == "card"]


def test_only_grounded_clear_and_new_cards_are_kept():
    chunks = [
        {**chunk(1), "text": "Entropi terimini Clausius 1865 yılında ortaya attı."},
        {**chunk(2), "text": "Carnot verimi iki kaynağın sıcaklığıyla sınırlıdır."},
    ]
    answer = (
        "S: Carnot verimini ne sınırlar?\nC: İki kaynağın sıcaklığı.\n\n"
        "S: Carnot verimini neler sınırlar?\nC: Kaynağın sıcaklığı.\n\n"
        "S: Bu metinde ne anlatılıyor?\nC: Entropi terimini.\n\n"
        "S: Kuantum bilgisayar kaç kübitle çalışır?\nC: Yaklaşık yüz kübitle çalışır.\n\n"
        "S: Entropi terimini kim ortaya attı?\nC: Clausius, 1865 yılında."
    )
    cards = make_cards(FakeServer({"content": answer}), chunks, 5)
    assert [(c["question"][:6], c["source"]["page"]) for c in cards] == [("Carnot", 2), ("Entrop", 1)]
    again = make_cards(FakeServer({"content": answer}), chunks, 5, cards)
    assert not again


def test_cards_are_spread_over_a_long_document():
    server = FakeServer(*[{"content": ""}] * 20)
    make_cards(server, LONG, 8)
    first = [b["messages"][1]["content"] for b in server.bodies[:2]]
    assert "parça4 " in first[0] and "parça10 " in first[1]
