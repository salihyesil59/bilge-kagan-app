"""local_library'nin okumadığı belge türleri: PowerPoint, Excel, EPUB ve HTML. Yalnızca standart kütüphane kullanılır.

Her işlev (yer, metin) parçaları döndürür. "page N" olan yer arayüzde sayfa numarası olarak görünür."""

from __future__ import annotations

import posixpath
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from local_library.servers.library.server import chunk_text
from local_library.servers.library.zim import html_to_text

ROWS_CHARS = 850  # tablo parçası: arama sonucunda modele kesilmeden gösterilecek boyda (bkz. agent.SNIPPET)
DATE_FORMATS = {*range(14, 23), *range(45, 48)}  # Excel'in yerleşik tarih ve saat biçimleri


def _name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _all(element: ET.Element, name: str) -> list[ET.Element]:
    return [e for e in element.iter() if _name(e) == name]


def _relation_id(element: ET.Element) -> str:
    """r:id özniteliği; ad alanı olmayan "id" başka bir şeydir."""
    return next((v for k, v in element.items() if k.endswith("}id")), "")


def _relations(archive: zipfile.ZipFile, part: str) -> dict[str, tuple[str, str]]:
    """Bir parçanın bağlantıları: kimlik -> (tür, arşivdeki yol)."""
    folder, file = posixpath.split(part)
    try:
        root = ET.fromstring(archive.read(f"{folder}/_rels/{file}.rels"))
    except KeyError:
        return {}
    return {
        r.get("Id", ""): (
            r.get("Type", "").rsplit("/", 1)[-1],
            posixpath.normpath(posixpath.join(folder, r.get("Target", ""))).lstrip("/"),
        )
        for r in root
        if r.get("TargetMode") != "External"
    }


# -- PowerPoint ----------------------------------------------------------------


def _lines(element: ET.Element) -> list[str]:
    """Slayttaki paragraflar; tablo satırı tek satırdır."""
    out = []
    for child in element:
        name = _name(child)
        if name == "tr":
            cells = ["".join(t.text or "" for t in _all(c, "t")) for c in _all(child, "tc")]
            out.append(" | ".join(" ".join(c.split()) for c in cells))
        elif name == "p":
            out.append(
                "".join("\n" if _name(e) == "br" else e.text or "" for e in child.iter() if _name(e) in ("t", "br"))
            )
        elif name != "Fallback":  # aynı içeriğin eski sürümler için ikinci kopyası
            out += _lines(child)
    return [line for line in out if line.strip(" |\n")]


def _notes(root: ET.Element) -> str:
    """Konuşmacı notu: not sayfasının "body" kutusu (diğer kutularda slayt numarası gibi alanlar vardır)."""
    bodies = [s for s in _all(root, "sp") if any(p.get("type") == "body" for p in _all(s, "ph"))]
    return "\n".join(line for body in bodies for line in _lines(body))


def pptx(path: Path) -> list[tuple[str, str]]:
    items = []
    with zipfile.ZipFile(path) as archive:
        main = "ppt/presentation.xml"
        relations = _relations(archive, main)
        slides = [relations[_relation_id(s)][1] for s in _all(ET.fromstring(archive.read(main)), "sldId")]
        for number, slide in enumerate(slides, 1):
            text = "\n".join(_lines(ET.fromstring(archive.read(slide))))
            for kind, target in _relations(archive, slide).values():
                if kind == "notesSlide" and (notes := _notes(ET.fromstring(archive.read(target)))):
                    text += f"\n\nNotlar: {notes}"
            items += [(f"page {number}", chunk) for chunk in chunk_text(text)]
    return items


# -- Excel ---------------------------------------------------------------------


def _date_styles(archive: zipfile.ZipFile) -> set[int]:
    """Tarih ya da saat gösteren hücre biçimlerinin numaraları."""
    try:
        root = ET.fromstring(archive.read("xl/styles.xml"))
    except KeyError:
        return set()
    dates = set(DATE_FORMATS)
    for f in _all(root, "numFmt"):
        code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", f.get("formatCode", ""))  # tırnaklı metin, renk ve para birimi
        if re.search(r"[ymdhs]", code, re.I):
            dates.add(int(f.get("numFmtId", 0)))
    formats = next(iter(_all(root, "cellXfs")), [])
    return {i for i, x in enumerate(formats) if int(x.get("numFmtId", 0)) in dates}


def _number(raw: str, is_date: bool, epoch: datetime) -> str:
    try:
        value = float(raw)
        if not is_date:
            return f"{value:.12g}" if abs(value) < 1e12 else raw  # 0.30000000000000004 -> 0.3
        moment = epoch + timedelta(seconds=round(value * 86400))
    except (ValueError, OverflowError):
        return raw
    if value < 1:
        return f"{moment:%H:%M}"
    return f"{moment:%d.%m.%Y}" if value == int(value) else f"{moment:%d.%m.%Y %H:%M}"


def _column(reference: str) -> int:
    n = 0
    for c in re.match(r"[A-Z]*", reference).group():
        n = n * 26 + ord(c) - 64
    return n


def _rows(root: ET.Element, shared: list[str], dates: set[int], epoch: datetime) -> list[str]:
    out = []
    for row in _all(root, "row"):
        cells: dict[int, str] = {}
        for at, c in enumerate(row, 1):
            kind = c.get("t", "n")
            raw = next((e.text or "" for e in c if _name(e) == "v"), "")
            if kind == "s":
                text = shared[int(raw)] if raw else ""
            elif kind == "inlineStr":
                text = "".join(t.text or "" for t in _all(c, "t"))
            elif kind == "b":
                text = "DOĞRU" if raw == "1" else "YANLIŞ"
            elif kind == "n":
                text = _number(raw, int(c.get("s", 0)) in dates, epoch) if raw else ""
            else:  # formülün metin sonucu, hata, ISO tarihi
                text = raw
            if text := " ".join(text.split()):
                cells[_column(c.get("r", "")) or at] = text
        if cells:
            # boş hücrenin yeri korunur ki değerler başlığın altında kalsın
            out.append("| " + " | ".join(cells.get(i, "") for i in range(1, max(cells) + 1)) + " |")
    return out


def _shared_strings(raw: bytes) -> list[str]:
    out = []
    for entry in ET.fromstring(raw):
        phonetic = {t for r in _all(entry, "rPh") for t in _all(r, "t")}  # Japonca okunuşlar
        out.append("".join(t.text or "" for t in _all(entry, "t") if t not in phonetic))
    return out


def xlsx(path: Path) -> list[tuple[str, str]]:
    """Sayfaların satırları. Her parça sayfa adıyla ve ilk satırla (çoğunlukla sütun başlıkları) başlar."""
    items = []
    with zipfile.ZipFile(path) as archive:
        main = "xl/workbook.xml"
        book, relations = ET.fromstring(archive.read(main)), _relations(archive, main)
        mac = any(p.get("date1904") in ("1", "true") for p in _all(book, "workbookPr"))
        epoch = datetime(1904, 1, 1) if mac else datetime(1899, 12, 30)
        strings = next((target for kind, target in relations.values() if kind == "sharedStrings"), "")
        shared = _shared_strings(archive.read(strings)) if strings else []
        dates = _date_styles(archive)
        for sheet in _all(book, "sheet"):
            kind, target = relations.get(_relation_id(sheet), ("", ""))
            rows = _rows(ET.fromstring(archive.read(target)), shared, dates, epoch) if kind == "worksheet" else []
            if not rows:  # boş sayfa ya da grafik sayfası
                continue
            name = sheet.get("name", "")
            head = name
            if len(rows[0]) <= ROWS_CHARS // 3:
                head += "\n" + rows.pop(0)
            block = head
            for row in rows:
                if block != head and len(block) + len(row) > ROWS_CHARS:
                    items.append((name, block))
                    block = head
                block += "\n" + row
            items.append((name, block))
    return items


# -- EPUB ve HTML --------------------------------------------------------------


def _decode(raw: bytes) -> str:
    """UTF-8 değilse sayfanın bildirdiği, o da yoksa Türkçe Windows kodlaması."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    declared = re.search(rb"(?:charset|encoding)\s*=\s*[\"']?([\w-]+)", raw[:2048], re.I)
    for encoding in ("utf-8-sig", declared.group(1).decode() if declared else "cp1254"):
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("cp1254", errors="replace")


def _numbered(chunks: list[str]) -> list[tuple[str, str]]:
    return [(f"part {i}", c) for i, c in enumerate(chunks, 1)]


def html(path: Path) -> list[tuple[str, str]]:
    return _numbered(chunk_text(html_to_text(_decode(path.read_bytes()))))


def epub(path: Path) -> list[tuple[str, str]]:
    """Kitabın bölümleri okuma sırasıyla."""
    chunks = []
    with zipfile.ZipFile(path) as archive:
        container = ET.fromstring(archive.read("META-INF/container.xml"))
        package = _all(container, "rootfile")[0].get("full-path", "")
        root = ET.fromstring(archive.read(package))
        files = {i.get("id"): urllib.parse.unquote(i.get("href", "")) for i in _all(root, "item")}
        for entry in _all(root, "itemref"):
            name = posixpath.normpath(posixpath.join(posixpath.dirname(package), files.get(entry.get("idref"), "")))
            if name in archive.namelist():
                chunks += chunk_text(html_to_text(_decode(archive.read(name))))
    return _numbered(chunks)


READERS = {".pptx": pptx, ".xlsx": xlsx, ".epub": epub, ".html": html, ".htm": html}
