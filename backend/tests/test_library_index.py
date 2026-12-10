"""The library index: classification, chapters, level ranges, unreadable reports, resume, the API.

Every book here is a tiny original PDF written by this file (hand-assembled, with text and an
outline). No real book is ever used; the library only ever lives in a temp folder.
"""

import pytest
from fastapi.testclient import TestClient

from app import db, library, main


# --- a minimal PDF writer ---------------------------------------------------------------

def make_pdf(pages: list[list[str] | None], outline: list[tuple[str, int]] | None = None) -> bytes:
    """pages: lines of text per page (None or [] = a page with no text, like a scan).
    outline: (title, 0-based page index) bookmarks."""
    objs: dict[int, bytes] = {}
    n = len(pages)
    page_ids = [4 + i * 2 for i in range(n)]
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R" + (b" /Outlines %d 0 R" % (4 + 2 * n) if outline else b"") + b" >>"
    objs[2] = b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in page_ids) + b"] /Count %d >>" % n
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for i, lines in enumerate(pages):
        body = "BT /F1 12 Tf 14 TL 50 700 Td " + " ".join(
            "(%s) Tj T*" % ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in (lines or [])
        ) + " ET"
        stream = body.encode("latin-1")
        objs[page_ids[i]] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                             b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (page_ids[i] + 1))
        objs[page_ids[i] + 1] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
    if outline:
        root = 4 + 2 * n
        first = root + 1
        objs[root] = b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>" % (
            first, first + len(outline) - 1, len(outline))
        for j, (title, pg) in enumerate(outline):
            oid = first + j
            parts = b"<< /Title (%s) /Parent %d 0 R /Dest [%d 0 R /Fit]" % (title.encode("latin-1"), root, page_ids[pg])
            if j > 0:
                parts += b" /Prev %d 0 R" % (oid - 1)
            if j < len(outline) - 1:
                parts += b" /Next %d 0 R" % (oid + 1)
            objs[oid] = parts + b" >>"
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


TEXT = "The lantern keeper walked the quiet harbour road while the tide came in and the gulls wheeled overhead."


def body(label: str) -> list[str]:
    return [f"{label}. {TEXT}", TEXT]


def adventure_pdf(pages=9) -> bytes:
    content = [body(f"Page {i + 1}") for i in range(pages)]
    content[0] = ["The Lantern Keeper's Debt", "An adventure for characters of 2nd to 5th level.", TEXT]
    content[3] = ["Chapter Two: The Harbour", "Suitable for 4th-level characters.", TEXT]
    return make_pdf(content, [("Chapter One: Arrival", 0), ("Chapter Two: The Harbour", 3), ("Chapter Three: The Light", 6)])


@pytest.fixture
def library_dir(tmp_path):
    root = tmp_path / "books"
    for sub in ("campaigns", "settings", "guidebooks"):
        (root / sub).mkdir(parents=True)
    (root / "campaigns" / "lantern_keeper.pdf").write_bytes(adventure_pdf())
    (root / "settings" / "harbour_lands.pdf").write_bytes(make_pdf([body("Setting 1"), body("Setting 2")]))
    (root / "guidebooks" / "sample_options.pdf").write_bytes(make_pdf([body("Option 1"), body("Option 2"), body("Option 3")]))
    return root


@pytest.fixture
def idx(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    return tmp_path


def rows():
    with library._connect() as conn:
        return {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM books")}


def chapters(rel):
    with library._connect() as conn:
        bid = conn.execute("SELECT id FROM books WHERE rel_path=?", (rel,)).fetchone()["id"]
        return [dict(r) for r in conn.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY idx", (bid,))]


# --- indexing -----------------------------------------------------------------------------

def test_library_index_classifies_by_folder_and_reads_pages(idx, library_dir):
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 3 and counts["unreadable"] == 0
    b = rows()
    assert b["campaigns/lantern_keeper.pdf"]["kind"] == "adventure"
    assert b["settings/harbour_lands.pdf"]["kind"] == "setting"
    assert b["guidebooks/sample_options.pdf"]["kind"] == "guidebook"
    assert b["campaigns/lantern_keeper.pdf"]["pages"] == 9
    assert b["guidebooks/sample_options.pdf"]["pages"] == 3
    assert all(r["status"] == "indexed" for r in b.values())


def test_library_index_is_full_text_searchable(idx, library_dir):
    library.index_library(library_dir)
    with library._connect() as conn:
        hits = conn.execute("SELECT rowid FROM pages_fts WHERE pages_fts MATCH 'lantern'").fetchall()
    assert hits


def test_library_index_reads_the_outline_into_chapters_with_page_ranges(idx, library_dir):
    library.index_library(library_dir)
    ch = chapters("campaigns/lantern_keeper.pdf")
    assert [(c["start_page"], c["end_page"]) for c in ch] == [(1, 3), (4, 6), (7, 9)]
    assert ch[1]["title"].startswith("Chapter Two")
    assert rows()["campaigns/lantern_keeper.pdf"]["has_outline"] == 1


def test_library_index_finds_adventure_and_chapter_levels(idx, library_dir):
    library.index_library(library_dir)
    book = rows()["campaigns/lantern_keeper.pdf"]
    assert (book["level_min"], book["level_max"]) == (2, 5)
    ch = chapters("campaigns/lantern_keeper.pdf")
    assert (ch[1]["level_min"], ch[1]["level_max"]) == (4, 4)
    assert ch[0]["level_min"] == 2 and ch[0]["level_max"] == 5
    assert ch[2]["level_min"] == 5 and ch[2]["level_src"] == "estimated"   # none stated: estimated from the book range
    # settings and guidebooks carry no level range
    assert rows()["settings/harbour_lands.pdf"]["level_min"] is None


def test_library_level_heuristics():
    assert library.find_levels("for characters of 1st to 4th level") == (1, 4)
    assert library.find_levels("An adventure for 3rd-5th level characters") == (3, 5)
    assert library.find_levels("Levels 5-8") == (5, 8)
    assert library.find_levels("a party of 7th-level characters") == (7, 7)
    assert library.find_levels("Level 5") == (5, 5)
    assert library.find_levels("a level 5 spell appears in the text") is None
    assert library.find_levels("nothing here") is None
    assert library.find_levels("characters of 9th to 40th level") is None


def test_library_index_falls_back_to_heading_detection_without_an_outline(idx, tmp_path):
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    pages = [body(f"p{i}") for i in range(6)]
    pages[0] = ["Chapter 1: First Steps", TEXT]
    pages[3] = ["Chapter 2: Deeper", TEXT]
    (root / "campaigns" / "plain.pdf").write_bytes(make_pdf(pages))
    library.index_library(root)
    ch = chapters("campaigns/plain.pdf")
    assert [(c["start_page"], c["end_page"]) for c in ch] == [(1, 3), (4, 6)]
    assert rows()["campaigns/plain.pdf"]["has_outline"] == 0


# --- books it can't read ----------------------------------------------------------------

def test_library_reports_unreadable_books_and_keeps_going(idx, library_dir):
    (library_dir / "campaigns" / "scan.pdf").write_bytes(make_pdf([None] * 6))
    (library_dir / "campaigns" / "pack.zip").write_bytes(b"PK\x03\x04 not really")
    (library_dir / "settings" / "broken.pdf").write_bytes(b"%PDF-1.4\n this is not a real pdf")
    (library_dir / "guidebooks" / "notes.txt").write_text("not a pdf")
    (library_dir / "guidebooks" / "page.pdf").write_text("<!DOCTYPE html><html>sign in</html>")
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 3 and counts["unreadable"] == 3 and counts["skipped"] == 1   # the zip was reported by the scan
    b = rows()
    assert "scanned" in b["campaigns/scan.pdf"]["reason"].lower()
    assert "archive" in b["campaigns/pack.zip"]["reason"].lower()
    assert "corrupt" in b["settings/broken.pdf"]["reason"].lower()
    assert "guidebooks/notes.txt" not in b   # a stray text file is not a book
    assert "web page" in b["guidebooks/page.pdf"]["reason"].lower()
    assert all(b[k]["status"] == "unreadable" for k in ("campaigns/scan.pdf", "campaigns/pack.zip",
                                                         "settings/broken.pdf"))


def test_library_encrypted_pdf_is_reported(idx, library_dir, monkeypatch):
    import pypdfium2 as pdfium

    def locked(path):
        raise pdfium.PdfiumError("Failed to load document (PDFium: Incorrect password error).")

    monkeypatch.setattr(pdfium, "PdfDocument", locked)
    library.index_library(library_dir)
    assert all("encrypted" in r["reason"].lower() for r in rows().values())


# --- once, and resumable ----------------------------------------------------------------

def test_library_rerun_skips_books_already_indexed(idx, library_dir, monkeypatch):
    library.index_library(library_dir)
    calls = []
    real = library.index_book
    monkeypatch.setattr(library, "index_book", lambda *a, **k: calls.append(a[2]["rel_path"]) or real(*a, **k))
    counts = library.index_library(library_dir)
    assert calls == [] and counts["skipped"] == 3 and counts["indexed"] == 0


def test_library_changed_book_is_reindexed(idx, library_dir):
    library.index_library(library_dir)
    p = library_dir / "settings" / "harbour_lands.pdf"
    p.write_bytes(make_pdf([body("New 1"), body("New 2"), body("New 3"), body("New 4")]))
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 1 and counts["skipped"] == 2
    assert rows()["settings/harbour_lands.pdf"]["pages"] == 4


def test_library_resumes_a_half_done_book_after_a_stop(idx, library_dir, monkeypatch):
    monkeypatch.setattr(library, "BATCH_PAGES", 2)
    seen_pages = []
    real = library._page_text

    def counting(doc, i):
        seen_pages.append(i)
        return real(doc, i)

    monkeypatch.setattr(library, "_page_text", counting)
    batches = {"n": 0}

    def stop():
        batches["n"] += 1
        return batches["n"] > 3     # one check before the book, then two batches (4 pages), then stop

    counts = library.index_library(library_dir, stop=stop)
    assert counts["stopped"] == 1
    half = rows()["campaigns/lantern_keeper.pdf"]
    assert half["status"] == "indexing" and half["pages_done"] == 4
    assert seen_pages == [0, 1, 2, 3]

    seen_pages.clear()
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 3
    # the resumed book read only pages 5..9 (indexes 4..8), nothing twice
    first_book_reads = [p for p in seen_pages[:5]]
    assert first_book_reads == [4, 5, 6, 7, 8]
    b = rows()["campaigns/lantern_keeper.pdf"]
    assert b["status"] == "indexed" and b["pages_done"] == 9
    with library._connect() as conn:
        n = conn.execute("SELECT count(*) FROM pages_fts WHERE rowid >= ? AND rowid < ?",
                         (library._rowid(b["id"], 0), library._rowid(b["id"] + 1, 0))).fetchone()[0]
    assert n == 9


def test_library_forgets_books_that_left_the_folder(idx, library_dir):
    library.index_library(library_dir)
    (library_dir / "guidebooks" / "sample_options.pdf").unlink()
    library.index_library(library_dir)
    assert "guidebooks/sample_options.pdf" not in rows()


def test_library_explicit_reindex_redoes_everything(idx, library_dir):
    library.index_library(library_dir)
    counts = library.index_library(library_dir, reindex=True)
    assert counts["indexed"] == 3 and counts["skipped"] == 0


# --- the API ----------------------------------------------------------------------------

@pytest.fixture
def client(idx, monkeypatch):
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


def test_library_api_without_a_library_everything_still_works(client):
    r = client.get("/api/library")
    assert r.status_code == 200
    body_ = r.json()
    assert body_["path"] == "" and body_["books"] == [] and body_["total"] == 0
    assert client.get("/api/settings").json()["library_path"] == ""
    assert client.post("/api/library/index").status_code == 400
    assert client.get("/api/templates").status_code == 200


def test_library_api_path_is_validated_and_stored(client, library_dir, tmp_path):
    assert client.put("/api/library", json={"path": str(tmp_path / "nope")}).status_code == 400
    r = client.put("/api/library", json={"path": str(library_dir)})
    assert r.status_code == 200 and r.json()["path"] == str(library_dir)
    assert r.json()["folders"] == {"campaigns": 1, "settings": 1, "guidebooks": 1}
    assert client.get("/api/settings").json()["library_path"] == str(library_dir)
    assert client.put("/api/library", json={"path": ""}).json()["path"] == ""


def test_library_api_indexes_in_the_background_and_never_returns_book_text(client, library_dir):
    (library_dir / "campaigns" / "pack.zip").write_bytes(b"PK\x03\x04")
    client.put("/api/library", json={"path": str(library_dir)})
    r = client.post("/api/library/index")
    assert r.status_code == 200 and r.json()["started"] is True
    library.wait(30)
    data = client.get("/api/library").json()
    assert data["total"] == 4 and data["done"] == 4 and data["indexed"] == 3 and data["unreadable"] == 1
    assert data["progress"]["running"] is False
    adv = next(b for b in data["books"] if b["path"] == "campaigns/lantern_keeper.pdf")
    assert adv["kind"] == "adventure" and adv["pages"] == 9 and adv["chapters"] == 3
    assert (adv["level_min"], adv["level_max"]) == (2, 5)
    bad = next(b for b in data["books"] if b["path"].endswith("pack.zip"))
    assert bad["status"] == "unreadable" and bad["reason"]
    raw = client.get("/api/library").text + client.post("/api/library/index").text
    for needle in ("keeper's debt", "harbour road", "Chapter Two", "gulls"):
        assert needle.lower() not in raw.lower()


def test_library_api_second_start_reports_already_running(client, library_dir, monkeypatch):
    import threading
    gate = threading.Event()
    real = library.index_library

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)

    monkeypatch.setattr(library, "index_library", slow)
    client.put("/api/library", json={"path": str(library_dir)})
    assert client.post("/api/library/index").json()["started"] is True
    again = client.post("/api/library/index").json()
    assert again == {"started": False, "already_running": True}
    assert client.put("/api/library", json={"path": ""}).status_code == 409
    gate.set()
    library.wait(30)
    assert client.get("/api/library").json()["indexed"] == 3


# --- review fixes: dashes, junk files, empty path, path changes, broken files -------------------

def test_library_level_ranges_with_en_and_em_dashes():
    assert library.find_levels("An adventure for 1st–3rd level characters.") == (1, 3)
    assert library.find_levels("Suitable for levels 3—5.") == (3, 5)
    assert library.find_levels("levels 4–6") == (4, 6)


def test_library_scan_skips_junk_and_reports_archives(idx, library_dir):
    g = library_dir / "guidebooks"
    for name in ("Thumbs.db", "desktop.ini", ".DS_Store", "~$notes.pdf", "book.pdf.crdownload", "x.part", "readme.txt"):
        (g / name).write_bytes(b"junk")
    (g / ".hidden").mkdir()
    (g / ".hidden" / "inside.pdf").write_bytes(make_pdf([body("h")]))
    for name in ("a.zip", "b.rar", "c.7z", "d.cbz", "e.epub"):
        (g / name).write_bytes(b"x")
    found = {rel for rel, _k, _p in library.scan_files(library_dir)}
    assert found == {"campaigns/lantern_keeper.pdf", "settings/harbour_lands.pdf", "guidebooks/sample_options.pdf",
                     *(f"guidebooks/{n}" for n in ("a.zip", "b.rar", "c.7z", "d.cbz", "e.epub"))}
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 3 and counts["unreadable"] == 0 and counts["skipped"] == 5   # archives are reported by the scan
    assert "e-book" in rows()["guidebooks/e.epub"]["reason"].lower()
    assert library.folder_counts(library_dir)["guidebooks"] == 6


def test_library_refuses_an_empty_path(idx):
    with pytest.raises(ValueError, match="No library folder"):
        library.index_library()
    with pytest.raises(ValueError):
        library.index_library("")
    assert library.folder_counts("") == {}


def test_library_changing_or_clearing_the_folder_drops_the_old_index(idx, library_dir, tmp_path):
    library.set_path(str(library_dir))
    library.index_library()
    assert library.status()["total"] == 3
    assert b"lantern keeper" in library.index_path().read_bytes().lower()
    other = tmp_path / "other"
    for sub in ("campaigns", "settings", "guidebooks"):
        (other / sub).mkdir(parents=True)
    library.set_path(str(other))
    assert library.status()["books"] == []
    assert b"lantern keeper" not in library.index_path().read_bytes().lower() if library.index_path().exists() else True
    library.set_path(str(library_dir))
    library.index_library()
    library.set_path("")
    st = library.status()
    assert st["books"] == [] and st["total"] == 0 and st["path"] == ""
    assert not library.index_path().exists() or b"lantern keeper" not in library.index_path().read_bytes().lower()


def test_library_index_for_another_folder_is_not_reused(idx, library_dir, tmp_path):
    library.set_path(str(library_dir))
    library.index_library()
    db.update_settings({"library_path": str(tmp_path)})   # changed behind the module's back
    assert library.status()["books"] == []
    (tmp_path / "campaigns").mkdir()
    library.index_library(tmp_path)
    assert library.status()["total"] == 0 and rows() == {}


def test_library_a_file_that_vanishes_or_cant_be_read_does_not_kill_the_run(idx, library_dir, monkeypatch):
    real_stat = library.os.stat
    bad = "harbour_lands.pdf"

    def flaky(p, *a, **k):
        if str(p).endswith(bad):
            raise PermissionError("denied")
        return real_stat(p, *a, **k)

    monkeypatch.setattr(library.os, "stat", flaky)
    counts = library.index_library(library_dir)
    assert counts["indexed"] == 2
    r = rows()["settings/harbour_lands.pdf"]
    assert r["status"] == "unreadable" and "unreadable" in r["reason"].lower()


def test_library_links_leading_outside_the_folder_are_skipped(idx, library_dir, tmp_path):
    outside = tmp_path / "elsewhere.pdf"
    outside.write_bytes(make_pdf([body("o")]))
    link = library_dir / "guidebooks" / "link.pdf"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    assert "guidebooks/link.pdf" not in {r for r, _k, _p in library.scan_files(library_dir)}


def test_library_long_paths_are_read_or_reported(idx, tmp_path):
    if library.os.name != "nt":
        pytest.skip("long-path prefix is Windows only")
    root = tmp_path / "books"
    deep = root / "guidebooks" / ("d" * 120) / ("e" * 120)
    library.os.makedirs(str(library._long(deep)))
    (library._long(deep) / "long.pdf").write_bytes(make_pdf([body("L1"), body("L2")]))
    found = [r for r, _k, _p in library.scan_files(root)]
    assert len(found) == 1
    library.index_library(root)
    (row,) = rows().values()
    assert row["status"] == "indexed" or row["reason"]


def test_library_heading_detection_reads_only_the_start_of_each_page(idx, tmp_path):
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    (root / "guidebooks" / "g.pdf").write_bytes(make_pdf([["Chapter One: Start", TEXT], [TEXT, TEXT]]))
    library.index_library(root)
    with library._connect() as conn:
        bid = conn.execute("SELECT id FROM books").fetchone()["id"]
        got = library._page_texts(conn, bid, 1, 2, chars=10)
    assert all(len(t) <= 10 for _p, t in got) and len(got) == 2
