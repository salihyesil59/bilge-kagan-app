"""Web araması ve sayfa okuma: local_library.web üzerine, yerel ağa kapalı bir istemci."""

from __future__ import annotations

import gzip
import http.cookiejar
import ipaddress
import math
import re
import socket
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date

from local_library import web
from local_library.servers import common
from local_library.web import WebError

__all__ = ["WebError", "fetch", "search", "urls"]

MAX_BYTES = 8 * 1024 * 1024


def urls(text: str) -> list[str]:
    """Metinde geçen http(s) adresleri."""
    return [u.rstrip(".,;:!?)]}'\"") for u in re.findall(r"https?://\S+", text)]


def check_public(url: str) -> None:
    """Yalnızca internetteki adresler: bilgisayarın kendisi ve yerel ağ açılmaz."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError("Yalnızca http ve https adresleri açılabilir.")
    for info in socket.getaddrinfo(parts.hostname, None):
        if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
            raise WebError("Yerel ağdaki adresler açılamaz.")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def search(query: str, n: int) -> list[dict]:
    """[{"title", "url", "text"}]. Sonuç yoksa ya da arama reddedildiyse WebError."""
    out = []
    # web.search sonuçları boş satırla ayrılmış bloklar olarak verir: "1. başlık", adres, özet
    for block in web.search(query[:300], n).split("\n\n"):
        title, url, *rest = [line.strip() for line in block.split("\n")]
        if url.startswith(("http://", "https://")):
            out.append({"title": re.sub(r"^\d+\. ", "", title), "url": url, "text": " ".join(rest)})
    return out


def join_cells(body: str) -> str:
    """Tablo hücrelerini "a | b | c" biçiminde tek satıra getirir; yoksa her hücre ayrı satıra düşer ve model hangi
    değerin hangi satıra ait olduğunu karıştırır."""

    def row(m: re.Match) -> str:
        cells = re.split(r"</t[dh]\s*>", m.group(1), flags=re.I)
        texts = [" ".join(re.sub(r"<[^>]+>", " ", c).split()) for c in cells]
        return "<p>" + " | ".join(t for t in texts if t) + "</p>"

    return re.sub(r"<tr\b[^>]*>(.*?)</tr\s*>", row, body, flags=re.S | re.I)


def join_short_lines(text: str) -> str:
    """Boş satırlar arasındaki kısa satır öbeğini (liste olarak yazılmış tablo satırı) tek satır yapar."""
    out = []
    for block in re.split(r"\n\s*\n", text):
        lines = [x.strip() for x in block.split("\n") if x.strip()]
        if 2 <= len(lines) <= 8 and all(len(x) <= 60 and x[0] not in "#-*•" for x in lines):
            lines = [" | ".join(lines)]
        out.append("\n".join(lines))
    rows = [line.split(" | ") for x in out if x for line in x.split("\n")]
    # her satırda yinelenen hücreler ("İndir", "Sürüm notları") bilgi taşımaz
    counts = Counter(c for row in rows if len(row) > 1 for c in set(row))
    return "\n".join(" | ".join(c for c in row if len(row) == 1 or counts[c] < 15) for row in rows)


MONTHS = {
    name: i % 12 + 1
    for i, name in enumerate(
        "ocak şubat mart nisan mayıs haziran temmuz ağustos eylül ekim kasım aralık "
        "jan feb mar apr may jun jul aug sep oct nov dec".split()
    )
}
DATE = re.compile(
    r"(?P<y1>20\d\d)-(?P<m1>\d\d)-(?P<d1>\d\d)"
    r"|\b(?P<d2>\d{1,2})[./](?P<m2>\d{1,2})[./](?P<y2>20\d\d)\b"
    r"|\b(?P<d3>\d{1,2}) (?P<m3>[^\W\d]{3,9})\.?,? (?P<y3>20\d\d)\b"
    r"|\b(?P<m4>[^\W\d]{3,9})\.? (?P<d4>\d{1,2}),? (?P<y4>20\d\d)\b"
)


def dates(line: str) -> list[date]:
    """Satırdaki tarihler: 2026-12-08, 08.12.2026, 8 Aralık 2026, Dec. 8, 2026."""
    out = []
    for m in DATE.finditer(line):
        year, month, day = next(v for i in "1234" if (v := m.group(f"y{i}", f"m{i}", f"d{i}"))[0])
        if not month.isdigit():
            name = month.replace("İ", "i").lower()
            month = MONTHS.get(name) or MONTHS.get(name[:3]) or 0
        try:
            out.append(date(int(year), int(month), int(day)))
        except ValueError:
            continue
    return out


def newest(text: str, today: date) -> list[str]:
    """Bugüne en yakın geçmiş tarihi taşıyan satırlar (en çok 3). Model listelerde en yeniyi güvenilir bulamıyor."""
    rows = [(max(past), line) for line in text.split("\n") if (past := [d for d in dates(line) if d <= today])]
    last = max((d for d, _ in rows), default=None)
    return [line[:200] for d, line in rows if d == last][:3] if len(rows) > 2 else []


BLOCK = 400  # karakter


def _words(text: str) -> set[str]:
    """Aranan kelimeler (ilk altı harfleriyle) ve 3.12.16 gibi bütün sayılar."""
    words = {w[: common.PREFIX_LETTERS] for w in common._words(text) if len(w) > 2 and w not in common.STOP_WORDS}
    return words | set(re.findall(r"\d+(?:[.,:]\d+)+|\d{2,}", text))


def excerpt(text: str, question: str, limit: int) -> str:
    """Uzun sayfanın soruyla en ilgili bölümleri, sayfadaki sırayla. Küçük model uzun ve birbirine benzeyen
    satırların içinden aranan değeri bulamaz."""
    if len(text) <= limit:
        return text
    blocks = [""]
    for line in text.split("\n"):
        if blocks[-1] and len(blocks[-1]) + len(line) > BLOCK:
            blocks.append("")
        blocks[-1] += line[:limit] + "\n"
    wanted, found = _words(question), [_words(b) for b in blocks]
    count = {w: sum(w in f for f in found) for w in wanted}
    score = [sum(math.log(1 + len(blocks) / count[w]) for w in wanted & f) for f in found]
    chosen, size = set(), 0
    for i in [0, *sorted(range(1, len(blocks)), key=lambda i: (-score[i], i))]:  # eşitlikte önce gelen
        if size + len(blocks[i]) <= limit:
            chosen.add(i)
            size += len(blocks[i])
    out, last = [], -1
    for i in sorted(chosen):
        if i != last + 1:
            out.append("[…]\n")
        out.append(blocks[i])
        last = i
    return "".join(out).strip()


def rank(hits: list[dict], question: str) -> list[dict]:
    """Arama sonuçları, sorudaki kelimeleri taşıyanlar önde. Az sonuçta geçen kelime ("Tekirdağ") hepsinde geçenden
    ("konsolosluk") ağır basar; eşitlikte arama motorunun sırası korunur."""
    wanted, found = _words(question), [_words(f"{h['title']}\n{h['text']}") for h in hits]
    count = {w: sum(w in f for f in found) for w in wanted}
    score = [sum(math.log(1 + len(hits) / count[w]) for w in wanted & f) for f in found]
    return [hits[i] for i in sorted(range(len(hits)), key=lambda i: -score[i])]


def fetch(url: str, max_chars: int) -> tuple[str, str]:
    """Sayfanın başlığı ve düz metni (en çok max_chars)."""
    check_public(url)
    headers = {"User-Agent": web.UA, "Accept-Language": "tr,en;q=0.7", "Accept-Encoding": "gzip"}
    # bazı siteler çerez almadan aynı adrese yönlendirip durur; çerezler bu istekle birlikte unutulur
    cookies = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    opener = urllib.request.build_opener(_Redirect, cookies)
    with opener.open(urllib.request.Request(url, headers=headers), timeout=web.TIMEOUT) as r:
        kind = r.headers.get_content_type()
        if not kind.startswith("text/") and kind not in ("application/xhtml+xml", "application/json"):
            raise WebError(f"Bu sayfa metin değil ({kind}).")
        raw = r.read(MAX_BYTES)
        if r.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        body = raw.decode(r.headers.get_content_charset() or "utf-8", errors="replace")
    if "html" in kind:
        body = join_cells(body)
    title, text = web.page_text(body, kind)
    if "html" in kind:
        text = join_short_lines(text)
    if not text.strip():
        raise WebError("Sayfada okunabilir metin yok.")
    return title, text[:max_chars] + ("\n[sayfanın devamı var]" if len(text) > max_chars else "")
