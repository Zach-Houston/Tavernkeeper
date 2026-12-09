"""Review fixes for the library index: folder-name case, hidden folders, re-index of unreadable rows,
sampled blank check, OCR flag and reasons, front and back matter detection. Original sample PDFs only."""

import pytest

from app import db, library, library_lookup as lk
from tests.test_library_index import body, make_pdf


@pytest.fixture
def idx(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    library._stop.clear()
    yield tmp_path
    library._stop.clear()


def rows():
    with library._connect() as conn:
        return {r["rel_path"]: dict(r) for r in conn.execute("SELECT * FROM books")}


def make_root(tmp_path, folder="campaigns"):
    root = tmp_path / "books"
    (root / folder).mkdir(parents=True)
    (root / folder / "one.pdf").write_bytes(make_pdf([body("One"), body("Two")]))
    db.update_settings({"library_path": str(root)})
    return root


# --- scan -------------------------------------------------------------------------------------------------

def test_library_scan_folder_names_are_case_insensitive(idx):
    root = make_root(idx, "Campaigns")
    found = [(rel, kind) for rel, kind, _p in library.scan_files(root)]
    assert found == [("Campaigns/one.pdf", "adventure")]              # once: not again as a stray "other"
    assert library.folder_counts(root)["campaigns"] == 1
    assert library.index_library(root)["indexed"] == 1
    assert [(r["kind"], r["status"]) for r in rows().values()] == [("adventure", "indexed")]


def test_library_scan_skips_hidden_and_system_folders_but_not_other_folders(idx):
    root = make_root(idx)
    for folder in ("$RECYCLE.BIN", "System Volume Information", ".git", "$Extend"):
        (root / folder).mkdir()
        (root / folder / "x.pdf").write_bytes(make_pdf([body("x")]))
    (root / "Downloads").mkdir()
    (root / "Downloads" / "real.pdf").write_bytes(make_pdf([body("y")]))
    found = {rel for rel, _k, _p in library.scan_files(root)}
    assert found == {"campaigns/one.pdf", "Downloads/real.pdf"}


# --- re-index -----------------------------------------------------------------------------------------------

def test_library_reindex_keeps_strays_and_archives_unreadable(idx):
    root = make_root(idx)
    (root / "stray.pdf").write_bytes(make_pdf([body("Stray")]))
    (root / "campaigns" / "pack.zip").write_bytes(b"PK\x03\x04")
    library.index_library(root)
    before = {k: (v["status"], v["reason"]) for k, v in rows().items()}
    assert before["stray.pdf"][0] == "unreadable" and before["campaigns/pack.zip"][0] == "unreadable"
    for kwargs in ({"reindex": True}, {"reindex": True, "only": "stray.pdf"}):
        library.index_library(root, **kwargs)
        r = rows()
        assert (r["stray.pdf"]["status"], r["stray.pdf"]["reason"]) == before["stray.pdf"]
        assert (r["campaigns/pack.zip"]["status"], r["campaigns/pack.zip"]["reason"]) == before["campaigns/pack.zip"]
        assert r["campaigns/one.pdf"]["status"] == "indexed"
    with library._connect() as conn:       # the stray's text was never read
        assert conn.execute("SELECT count(*) FROM pages_fts WHERE pages_fts MATCH 'Stray'").fetchone()[0] == 0


def test_library_index_book_never_reads_a_stray(idx):
    root = make_root(idx)
    (root / "stray.pdf").write_bytes(make_pdf([body("Stray")]))
    with library._connect() as conn:
        library._sync_books(conn, root)
        conn.execute("UPDATE books SET status='pending', reason=NULL WHERE rel_path='stray.pdf'")
        conn.commit()
        row = conn.execute("SELECT * FROM books WHERE rel_path='stray.pdf'").fetchone()
        assert library.index_book(conn, root, row) == "unreadable"
        assert conn.execute("SELECT reason FROM books WHERE rel_path='stray.pdf'").fetchone()[0] == library.STRAY_REASON


# --- OCR flag, reasons, the blank check ----------------------------------------------------------------------

def test_library_ocr_failure_flag_is_cleared_each_run(idx, monkeypatch):
    monkeypatch.setattr(library, "_ocr_failed", "OCR engine failed to start (X)")
    library.index_library(make_root(idx))
    assert library._ocr_failed == ""


def test_library_blank_start_reason_depends_on_whether_ocr_is_installed(idx, monkeypatch):
    # 60 blank pages then 100 text pages: under half the sample is blank (no OCR), but the start is all blank
    pdf = make_pdf([None] * 60 + [body(f"T{i}") for i in range(100)])
    root = idx / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "campaigns" / "late.pdf").write_bytes(pdf)
    db.update_settings({"library_path": str(root)})
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    assert library.index_library(root)["unreadable"] == 1
    reason = rows()["campaigns/late.pdf"]["reason"]
    assert "isn't mostly scanned" in reason and "isn't installed" not in reason
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    library.index_library(root, reindex=True)
    assert "isn't installed" in rows()["campaigns/late.pdf"]["reason"]


def test_library_blank_share_samples_pages_and_can_be_stopped(monkeypatch):
    looked = []
    monkeypatch.setattr(library, "_safe_page_text", lambda doc, i: looked.append(i) or "")
    assert library._blank_share(None, 500) == 1.0
    first = list(looked)
    assert len(first) <= library.BLANK_SAMPLE_PAGES and first == sorted(set(first)) and first[-1] > 400   # spread out
    looked.clear()
    library._blank_share(None, 500)
    assert looked == first                                          # deterministic
    looked.clear()
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 3
    with pytest.raises(library._StopIndexing):
        library._blank_share(None, 500, stop)
    assert len(looked) == 3


# --- front and back matter ----------------------------------------------------------------------------------

def entries(*spec):
    out, page = [], 1
    for i, (title, span) in enumerate(spec, 1):
        out.append({"chapter": i, "title": title, "start_page": page, "end_page": page + span - 1})
        page += span
    return out


def kinds(*spec):
    return lk.classify_matter(entries(*spec))


def test_library_front_matter_is_found_by_title_or_one_page_before_the_first_chapter():
    assert kinds(("Cover", 1), ("Credits", 1), ("Table of Contents", 2), ("Introduction", 2),
                 ("Chapter 1: The Gate", 9), ("Chapter 2: The Stair", 9), ("Appendix A: Monsters", 4),
                 ("Index", 2)) == ["front"] * 4 + [None, None, "back", "back"]
    assert kinds(("COVER", 1), ("Maps", 1), ("The Gate", 8), ("The Stair", 8)) == ["front", "front", None, None]
    assert kinds(("Back Cover", 1)) == [None]                       # at least one entry stays a chapter
    assert kinds(("Credits", 1), ("Legal", 1)) == [None, "back"]    # nothing but matter: the first stays a chapter


def test_library_front_matter_rule_is_conservative():
    # a long introduction is adventure text, and a chapter that mentions a cover is a chapter
    assert kinds(("Introduction", 6), ("Chapter 1", 9), ("Chapter 2", 9)) == [None] * 3
    assert kinds(("Cover", 1), ("Covered Bridge", 8), ("Index of Shadows", 8)) == ["front", None, None]
    assert kinds(("The Gate", 8), ("Credits", 1), ("The Stair", 8)) == [None, None, None]   # only runs at the ends


def test_library_outline_marks_matter_and_a_book_with_no_chapters_is_one_chapter(idx):
    root = idx / "books"
    (root / "campaigns").mkdir(parents=True)
    pages = [body(f"P{i}") for i in range(1, 11)]
    (root / "campaigns" / "adv.pdf").write_bytes(make_pdf(pages, [
        ("Cover", 0), ("Credits", 1), ("Contents", 2), ("Chapter 1: The Gate", 3), ("Chapter 2: The Stair", 6),
        ("Appendix A: Monsters", 9)]))
    (root / "campaigns" / "plain.pdf").write_bytes(make_pdf([body("A"), body("B"), body("C")]))
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    out = lk.chapter_outline("campaigns/adv.pdf")
    assert [c["matter"] for c in out] == ["front"] * 3 + [None, None, "back"]
    assert lk.first_content(out) == 4
    plain = lk.chapter_outline("campaigns/plain.pdf")
    assert [(c["chapter"], c["start_page"], c["end_page"], c["matter"]) for c in plain] == [(1, 1, 3, None)]
    assert lk.chapter_start("campaigns/plain.pdf", 1)               # its text is reachable as chapter 1
    assert lk.find_passages("campaigns/plain.pdf", ["B"], chapter=1) is not None


def test_library_chapter_start_reads_only_a_few_pages(idx, monkeypatch):
    root = idx / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "campaigns" / "long.pdf").write_bytes(make_pdf([body(f"Long {i}") for i in range(60)]))
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    fetched = []

    class Spy:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, sql, *a):
            cur = self.conn.execute(sql, *a)
            if "ORDER BY rowid LIMIT" in sql:
                rows_ = cur.fetchall()
                fetched.append(len(rows_))
                return type("R", (), {"fetchall": lambda s: rows_})()
            return cur

        def __getattr__(self, name):
            return getattr(self.conn, name)

    import contextlib
    real = lk._connect

    @contextlib.contextmanager
    def spied():
        with real() as conn:
            yield Spy(conn)

    monkeypatch.setattr(lk, "_connect", spied)
    assert len(lk.chapter_start("campaigns/long.pdf", 1, max_passages=3)) == 3
    assert fetched and fetched[0] <= 3 + lk.CHAPTER_START_SPARE
