from __future__ import annotations

import zipfile

import pytest

from bilge_kagan import extract

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
R = f'xmlns:r="{REL}"'


def archive(path, parts):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return path


def rels(*entries):
    items = "".join(f'<Relationship Id="{i}" Type="{REL}/{kind}" Target="{to}"/>' for i, kind, to in entries)
    return f"<Relationships>{items}</Relationships>"


def test_slides_come_in_presentation_order_with_tables_and_notes(tmp_path):
    def slide(body):
        return f'<p:sld xmlns:p="p" xmlns:a="a">{body}</p:sld>'

    cells = "".join(f"<a:tc><a:p><a:t>{t}</a:t></a:p></a:tc>" for t in ("Yıl", "Satış"))
    notes = (
        '<p:notes xmlns:p="p" xmlns:a="a"><p:sp><p:ph type="body"/><a:p><a:t>Yavaş anlat</a:t></a:p></p:sp>'
        '<p:sp><p:ph type="sldNum"/><a:p><a:t>7</a:t></a:p></p:sp></p:notes>'
    )
    path = archive(
        tmp_path / "a.pptx",
        {
            "ppt/presentation.xml": f'<p {R}><sldId id="256" r:id="r2"/><sldId id="257" r:id="r1"/></p>',
            "ppt/_rels/presentation.xml.rels": rels(
                ("r1", "slide", "slides/slide1.xml"), ("r2", "slide", "/ppt/slides/slide2.xml")
            ),
            "ppt/slides/slide1.xml": slide(f"<a:tbl><a:tr>{cells}</a:tr></a:tbl>"),
            "ppt/slides/slide2.xml": slide("<a:p><a:r><a:t>Bir</a:t></a:r><a:r><a:t>inci</a:t></a:r></a:p>"),
            "ppt/slides/_rels/slide1.xml.rels": rels(("n", "notesSlide", "../notesSlides/n1.xml")),
            "ppt/notesSlides/n1.xml": notes,
        },
    )
    assert extract.pptx(path) == [("page 1", "Birinci"), ("page 2", "Yıl | Satış\n\nNotlar: Yavaş anlat")]


HEAD = '<row><c r="A1" t="s"><v>0</v></c><c r="C1" t="s"><v>1</v></c></row>'


def workbook(path, rows):
    return archive(
        path,
        {
            "xl/workbook.xml": f'<w {R}><sheet name="Satış" r:id="r1"/></w>',
            "xl/_rels/workbook.xml.rels": rels(
                ("r1", "worksheet", "worksheets/sheet1.xml"), ("r2", "sharedStrings", "sharedStrings.xml")
            ),
            "xl/sharedStrings.xml": "<sst><si><t>Tarih</t></si><si><r><t>Tu</t></r><r><t>tar</t></r></si></sst>",
            "xl/styles.xml": '<s><numFmt numFmtId="170" formatCode="dd\\.mm\\.yyyy"/>'
            '<numFmt numFmtId="171" formatCode="#,##0.00 &quot;adet&quot;"/><cellXfs><xf numFmtId="0"/>'
            '<xf numFmtId="170"/><xf numFmtId="171"/><xf numFmtId="22"/></cellXfs></s>',
            "xl/worksheets/sheet1.xml": f"<w><sheetData>{HEAD}{rows}</sheetData></w>",
        },
    )


def test_dates_numbers_and_empty_cells(tmp_path):
    row = (
        '<row><c r="A2" s="1"><v>45658</v></c><c r="C2" s="2"><v>0.30000000000000004</v></c>'
        '<c r="D2" s="3"><v>45658.5</v></c><c r="E2" t="b"><v>1</v></c></row>'
    )
    items = extract.xlsx(workbook(tmp_path / "a.xlsx", row))
    assert items == [("Satış", "Satış\n| Tarih |  | Tutar |\n| 01.01.2025 |  | 0.3 | 01.01.2025 12:00 | DOĞRU |")]


def test_every_part_of_a_long_table_has_the_column_names(tmp_path):
    rows = "".join(f'<row><c r="A{i}"><v>{i}</v></c></row>' for i in range(2, 400))
    items = extract.xlsx(workbook(tmp_path / "a.xlsx", rows))
    assert len(items) > 2 and all(text.startswith("Satış\n| Tarih |  | Tutar |\n") for _, text in items)
    assert all(len(text) <= extract.ROWS_CHARS + 10 for _, text in items)


def test_epub_is_read_in_spine_order(tmp_path):
    path = archive(
        tmp_path / "a.epub",
        {
            "META-INF/container.xml": '<c><rootfile full-path="OEBPS/kitap.opf"/></c>',
            "OEBPS/kitap.opf": '<p><item id="b" href="b%201.xhtml"/><item id="a" href="a.xhtml"/>'
            '<item id="x" href="yok.xhtml"/><itemref idref="b"/><itemref idref="x"/><itemref idref="a"/></p>',
            "OEBPS/a.xhtml": "<html><body><p>İkinci bölüm</p></body></html>",
            "OEBPS/b 1.xhtml": "<html><head><style>p{}</style></head><body><p>Birinci bölüm</p></body></html>",
        },
    )
    assert extract.epub(path) == [("part 1", "Birinci bölüm"), ("part 2", "İkinci bölüm")]


@pytest.mark.parametrize(
    "encoding, head", [("utf-8", ""), ("cp1254", ""), ("iso-8859-9", '<meta charset="iso-8859-9">')]
)
def test_html_encodings(tmp_path, encoding, head):
    page = f"<html><head>{head}<script>x=1</script></head><body><p>Işığın şiddeti</p></body></html>"
    path = tmp_path / "a.html"
    path.write_bytes(page.encode(encoding))
    assert extract.html(path) == [("part 1", "Işığın şiddeti")]
