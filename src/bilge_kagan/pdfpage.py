"""Kaynak panelindeki PDF sayfası: PNG görüntüsü, cevaptaki cümleye en çok uyan yeri işaretli."""

from __future__ import annotations

import re
import struct
import zlib
from pathlib import Path

import pypdfium2
from local_library.servers.library.extract import _PDFIUM

from bilge_kagan.agent import stems

WIDTH = 1200  # piksel
MARK = (255, 232, 120)  # işaretin rengi: beyaz kâğıtta sarı, yazı siyah kalır


def _png(pixels) -> bytes:
    """RGB dizisinden PNG (uygulama paketinde görüntü kitaplığı yok)."""
    height, width = pixels.shape[:2]
    raw = b"".join(b"\0" + row.tobytes() for row in pixels)

    def part(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(raw, 4)) + part(b"IEND", b"")


def find(text: str, quote: str) -> tuple[int, int] | None:
    """Metinde quote'a en çok benzeyen cümlenin yeri (başlangıç, uzunluk); yeterince benzeyen yoksa None."""
    wanted = stems(quote)
    best, place = 0.0, None
    for m in re.finditer(r"(?:[^.!?]|[.!?](?=\S))+[.!?]*", text):
        words = stems(m.group())
        common = len(words & wanted)
        if common < 2 or common < 0.3 * min(len(words), len(wanted)):
            continue
        score = common / len(wanted) + common / len(words)
        if score > best:
            start = m.start() + len(m.group()) - len(m.group().lstrip())
            best, place = score, (start, len(m.group().strip()))
    return place


def view(path: Path, number: int, quote: str = "") -> bytes:
    """Sayfanın (1'den başlar) PNG'si."""
    with _PDFIUM:
        doc = pypdfium2.PdfDocument(path)
        try:
            if not 1 <= number <= len(doc):
                raise ValueError("Bu belgede böyle bir sayfa yok.")
            page = doc[number - 1]
            width, height = page.get_size()
            bitmap = page.render(scale=min(WIDTH / width, 3 * WIDTH / height), rev_byteorder=True)
            pixels = bitmap.to_numpy()[:, :, :3].copy()
            textpage = page.get_textpage()
            place = find(textpage.get_text_range(), quote) if quote else None
            if place:
                convert = bitmap.get_posconv(page)
                for i in range(textpage.count_rects(*place)):
                    left, bottom, right, top = textpage.get_rect(i)
                    xs, ys = zip(convert.to_bitmap(left, bottom), convert.to_bitmap(right, top), strict=True)
                    area = pixels[max(0, min(ys) - 2) : max(ys) + 2, max(0, min(xs) - 2) : max(xs) + 2]
                    for channel, value in enumerate(MARK):
                        area[:, :, channel] = area[:, :, channel].astype("uint16") * value // 255
        finally:
            doc.close()
    return _png(pixels)
