"""Local OCR for scanned library books.

The sample "scans" are tiny original PDFs made here: each page is just a picture of some invented
text (no text layer). No real book is ever used.
"""

import io

import pytest
from PIL import Image, ImageDraw, ImageFont

from app import db, library

ocr_installed = library.ocr_available()
needs_ocr = pytest.mark.skipif(not ocr_installed, reason="rapidocr-onnxruntime isn't installed")


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:        # an old Pillow without sized default fonts
        return ImageFont.load_default()


def page_image(lines: list[str] | None) -> bytes:
    img = Image.new("RGB", (1240, 600), "white")
    d = ImageDraw.Draw(img)
    for n, line in enumerate(lines or []):
        d.text((60, 60 + n * 110), line, font=_font(64), fill="black")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def make_scan_pdf(pages: list[list[str] | None]) -> bytes:
    """A PDF whose every page is one full-page picture (JPEG) and carries no text layer."""
    objs: dict[int, bytes] = {}
    n = len(pages)
    ids = [3 + i * 3 for i in range(n)]            # page, contents, image
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in ids) + b"] /Count %d >>" % n
    for pid, lines in zip(ids, pages):
        jpg = page_image(lines)
        objs[pid] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 620 300] /Resources << /XObject << /Im0 %d 0 R >> >> "
                     b"/Contents %d 0 R >>" % (pid + 2, pid + 1))
        draw = b"q 620 0 0 300 0 0 cm /Im0 Do Q"
        objs[pid + 1] = b"<< /Length %d >>\nstream\n" % len(draw) + draw + b"\nendstream"
        objs[pid + 2] = (b"<< /Type /XObject /Subtype /Image /Width 1240 /Height 600 /ColorSpace /DeviceRGB "
                         b"/BitsPerComponent 8 /Filter /DCTDecode /Length %d >>\nstream\n" % len(jpg)
                         + jpg + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for oid in sorted(objs):
        offsets[oid] = len(out)
        out += b"%d 0 obj\n" % oid + objs[oid] + b"\nendobj\n"
    xref = len(out)
    size = max(objs) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for oid in range(1, size):
        out += b"%010d 00000 n \n" % offsets[oid]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref)
    return bytes(out)


WORDS = ["lantern harbour", "mossy cellar", "copper bridge", "silver orchard", "winter market", "quiet lighthouse"]


def scan_pages(n: int) -> list[list[str] | None]:
    return [[f"Page {i + 1} of the scan", WORDS[i % len(WORDS)] + " door"] for i in range(n)]


@pytest.fixture
def idx(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    library._stop.clear()
    yield tmp_path
    library._stop.clear()       # a test that stops a run must not stop the next test's


def lib_with(tmp_path, pdf: bytes, name="scan.pdf"):
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "campaigns" / name).write_bytes(pdf)
    db.update_settings({"library_path": str(root)})
    return root


def book_row():
    with library._connect() as conn:
        return dict(conn.execute("SELECT * FROM books").fetchone())


def search(term: str) -> list[int]:
    with library._connect() as conn:
        return [r["rowid"] % library.PAGE_ROWID_SPAN
                for r in conn.execute("SELECT rowid FROM pages_fts WHERE pages_fts MATCH ?", (term,))]


@needs_ocr
def test_library_ocr_indexes_an_image_only_pdf_and_it_is_searchable(idx):
    root = lib_with(idx, make_scan_pdf(scan_pages(3)))
    counts = library.index_library(root)
    assert counts["indexed"] == 1 and counts["unreadable"] == 0
    b = book_row()
    assert b["status"] == "indexed" and b["ocr_pages"] == 3
    assert 2 in search("mossy") and 3 in search("copper")
    s = library.status()
    book = s["books"][0]
    assert book["ocr"] is True and book["ocr_pages"] == 3 and s["ocr_available"] is True


@needs_ocr
def test_library_ocr_only_reads_pages_without_a_text_layer(idx, monkeypatch):
    from tests.test_library_index import body, make_pdf
    root = lib_with(idx, make_pdf([body("Text 1"), body("Text 2")]), "text.pdf")
    called = []
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: called.append(i) or "")
    library.index_library(root)
    assert called == []
    assert book_row()["ocr_pages"] == 0 and library.status()["books"][0]["ocr"] is False


@needs_ocr
def test_library_ocr_resumes_without_redoing_finished_pages(idx, monkeypatch):
    monkeypatch.setattr(library, "BATCH_PAGES", 2)
    root = lib_with(idx, make_scan_pdf(scan_pages(6)))
    real = library._ocr_page
    seen: list[int] = []

    def counting(doc, i):
        seen.append(i)
        return real(doc, i)

    monkeypatch.setattr(library, "_ocr_page", counting)
    batches = {"n": 0}

    def stop():                       # let two batches (4 pages) finish, then stop
        batches["n"] += 1
        return batches["n"] > 3

    counts = library.index_library(root, stop=stop)
    assert counts["stopped"] == 1
    b = book_row()
    assert b["status"] == "indexing" and 0 < b["pages_done"] < 6 and b["ocr_pages"] == b["pages_done"]
    first_run = list(seen)
    seen.clear()
    library._stop.clear()
    counts = library.index_library(root)
    assert counts["indexed"] == 1
    assert not set(seen) & set(first_run)            # no finished page was OCR'd twice
    assert sorted(first_run + seen) == list(range(6))
    assert book_row()["ocr_pages"] == 6


@needs_ocr
def test_library_ocr_stops_inside_a_batch_and_keeps_the_pages_read(idx, monkeypatch):
    root = lib_with(idx, make_scan_pdf(scan_pages(5)))
    calls = {"n": 0}
    real = library._ocr_page

    def one_then_stop(doc, i):
        calls["n"] += 1
        return real(doc, i)

    monkeypatch.setattr(library, "_ocr_page", one_then_stop)
    counts = library.index_library(root, stop=lambda: calls["n"] >= 2)
    assert counts["stopped"] == 1
    b = book_row()
    assert b["pages_done"] == 2 == b["ocr_pages"]


def test_library_ocr_without_text_reports_scanned_ocr_found_nothing(idx, monkeypatch):
    from tests.test_library_index import make_pdf
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: "")
    root = lib_with(idx, make_pdf([None] * 6))
    counts = library.index_library(root)
    assert counts["unreadable"] == 1
    assert "OCR found no text" in book_row()["reason"] and "scanned" in book_row()["reason"].lower()


def test_library_ocr_unavailable_reports_the_scan_as_before(idx, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    boom = []
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: boom.append(i) or "x" * 100)
    root = lib_with(idx, make_scan_pdf(scan_pages(3)))
    counts = library.index_library(root)
    assert counts["unreadable"] == 1 and not boom
    b = book_row()
    assert b["status"] == "unreadable" and "scanned" in b["reason"].lower() and "no text layer" in b["reason"]
    assert library.status()["ocr_available"] is False


def test_library_ocr_engine_failure_on_a_page_is_that_pages_problem(idx, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: True)

    def broken(doc, i):
        raise RuntimeError("model failed")

    monkeypatch.setattr(library, "_ocr_page", broken)
    counts = library.index_library(lib_with(idx, make_scan_pdf(scan_pages(2))))
    assert counts["unreadable"] == 1
    assert "OCR failed" in book_row()["reason"] and "found no text" not in book_row()["reason"]


@pytest.fixture
def fresh_ocr(monkeypatch):
    monkeypatch.setattr(library, "_ocr_engine", None)
    monkeypatch.setattr(library, "_ocr_failed", "")
    monkeypatch.setattr(library, "_ocr_missing", False)


def test_library_broken_ocr_engine_is_built_once_and_the_reason_says_it_failed(idx, monkeypatch, fresh_ocr):
    import sys
    import types
    built = []

    class Broken:
        def __init__(self):
            built.append(1)
            raise RuntimeError("no model")

    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", types.SimpleNamespace(RapidOCR=Broken))
    counts = library.index_library(lib_with(idx, make_scan_pdf(scan_pages(4))))
    assert counts["unreadable"] == 1 and len(built) == 1
    assert "OCR failed" in book_row()["reason"]


def test_library_ocr_drops_low_confidence_lines(idx, monkeypatch, fresh_ocr):
    box = [[0, 0], [1, 0], [1, 1], [0, 1]]
    result = [[box, "keep this sure line", "0.93"], [box, "noise garbage", 0.2], [box, "another good line", 0.5]]
    monkeypatch.setattr(library, "_get_ocr", lambda: (lambda image: (result, None)))
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    root = lib_with(idx, make_scan_pdf(scan_pages(2)))
    assert library.index_library(root)["indexed"] == 1
    assert search("sure") and search("another") and not search("garbage")


def test_library_noise_only_ocr_page_stays_blank(idx, monkeypatch, fresh_ocr):
    box = [[0, 0], [1, 0], [1, 1], [0, 1]]
    monkeypatch.setattr(library, "_get_ocr", lambda: (lambda image: ([[box, "x" * 60, 0.1]], None)))
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    counts = library.index_library(lib_with(idx, make_scan_pdf(scan_pages(2))))
    assert counts["unreadable"] == 1 and "found no text" in book_row()["reason"]


def _mostly_text(blank: int, text: int):
    from tests.test_library_index import body, make_pdf
    return make_pdf([body(f"Text {i}") for i in range(text)] + [None] * blank)


def test_library_text_book_with_a_few_image_pages_is_not_ocrd(idx, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    called = []
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: called.append(i) or "map legend text here ok")
    root = lib_with(idx, _mostly_text(blank=2, text=6))
    assert library.index_library(root)["indexed"] == 1
    assert called == [] and book_row()["ocr_pages"] == 0 and book_row()["blank_pages"] == 2


def test_library_mostly_blank_book_is_ocrd(idx, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    called = []
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: called.append(i) or "recovered words from a picture")
    root = lib_with(idx, _mostly_text(blank=5, text=3))
    assert library.index_library(root)["indexed"] == 1
    assert sorted(called) == [3, 4, 5, 6, 7] and book_row()["ocr_pages"] == 5


def test_library_ocr_decision_is_the_same_on_resume(idx, monkeypatch):
    monkeypatch.setattr(library, "BATCH_PAGES", 2)
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    called = []
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: called.append(i) or "recovered words from a picture")
    root = lib_with(idx, _mostly_text(blank=6, text=2))   # the text pages come first, the blanks later
    n = {"n": 0}

    def stop():
        n["n"] += 1
        return n["n"] > 2          # stop after the first batch
    assert library.index_library(root, stop=stop)["stopped"] == 1
    assert book_row()["status"] == "indexing"
    library._stop.clear()
    assert library.index_library(root)["indexed"] == 1
    assert sorted(called) == [2, 3, 4, 5, 6, 7] and book_row()["ocr_pages"] == 6


def test_library_zip_and_stray_pdf_are_reported_straight_after_the_scan(idx):
    from tests.test_library_index import body, make_pdf
    root = lib_with(idx, make_pdf([body("One")]), "one.pdf")
    (root / "campaigns" / "pack.zip").write_bytes(b"PK\x03\x04")
    (root / "stray.pdf").write_bytes(make_pdf([body("Two")]))
    (root / "extras").mkdir()
    (root / "extras" / "loose.epub").write_bytes(b"x")
    (root / "extras" / "notes.txt").write_text("not a book")
    (root / "extras" / ".hidden.pdf").write_bytes(b"x")
    with library._connect() as conn:
        library._sync_books(conn, root)          # the scan only: nothing has been indexed yet
        rows = {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM books")}
    assert rows["campaigns/one.pdf"]["status"] == "pending"
    assert rows["campaigns/pack.zip"]["status"] == "unreadable" and "archive" in rows["campaigns/pack.zip"]["reason"].lower()
    for rel in ("stray.pdf", "extras/loose.epub"):
        assert rows[rel]["status"] == "unreadable" and "campaigns, settings or guidebooks" in rows[rel]["reason"]
    assert "extras/notes.txt" not in rows and "extras/.hidden.pdf" not in rows
    assert library.folder_counts(root)["campaigns"] == 2    # strays don't count toward the three folders


def test_library_progress_says_scanning_until_the_folder_is_listed(idx, monkeypatch):
    from tests.test_library_index import body, make_pdf
    root = lib_with(idx, make_pdf([body("One")]), "one.pdf")
    db.update_settings({"library_path": str(root)})
    phases = []
    real = library._sync_books

    def spy(conn, r):
        phases.append(library.progress()["phase"])
        return real(conn, r)

    monkeypatch.setattr(library, "_sync_books", spy)
    assert library.start_background()
    library.wait(30)
    assert phases == ["scanning"]
    assert library.progress()["phase"] is None and library.status()["progress"]["running"] is False


def test_library_big_pdf_survives_start_stop_start(idx):
    """A 3000-page book: stop and start again and again, it resumes and finishes without a crash."""
    import time
    from tests.test_library_index import body, make_pdf
    pages = [body(f"Page {i + 1}") for i in range(3000)]
    root = lib_with(idx, make_pdf(pages, [(f"Chapter {k}", k * 100) for k in range(30)]), "big.pdf")
    db.update_settings({"library_path": str(root)})
    for n in range(5):
        assert library.start_background()
        time.sleep(0.05 + 0.1 * n)
        library.request_stop()
        library.wait(60)
        assert not library.is_running() and library.progress()["error"] is None
    assert library.start_background()
    library.wait(120)
    b = library.status()["books"][0]
    assert b["status"] == "indexed" and b["pages"] == 3000 and b["chapters"] == 30
