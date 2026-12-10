"""Chapters from real-world PDF outlines: wrappers, page-per-bookmark outlines, nested levels, text headings,
level phrases, the rebuild from stored pages and the campaign's chapter surviving a re-chaptering.

Every book is a tiny original PDF written here (with a nested outline writer); no real book is used.
"""

import pytest

from app import campaign_library as cl, db, library, library_lookup as lk
from tests.test_library_index import make_pdf

TEXT = "The salt road ran past the old wall while the carts rolled on and the rooks circled the towers."


def page(label: str, *extra: str) -> list[str]:
    return [*extra, f"{label}. {TEXT}", TEXT]


# --- a PDF writer with a nested outline --------------------------------------------------------------

def make_nested_pdf(pages: list[list[str]], outline: list[tuple[int, str, int]]) -> bytes:
    """outline: (level, title, 0-based page) in document order; level 0 is the top."""
    n = len(pages)
    page_ids = [4 + i * 2 for i in range(n)]
    root = 4 + 2 * n
    objs: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R /Outlines %d 0 R >>" % root,
        2: b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % i for i in page_ids) + b"] /Count %d >>" % n,
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    for i, lines in enumerate(pages):
        body = "BT /F1 12 Tf 14 TL 50 700 Td " + " ".join(
            "(%s) Tj T*" % ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines) + " ET"
        stream = body.encode("latin-1")
        objs[page_ids[i]] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                             b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (page_ids[i] + 1))
        objs[page_ids[i] + 1] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
    ids = [root + 1 + j for j in range(len(outline))]
    parent: list[int | None] = []
    stack: list[int] = []
    for j, (lv, _t, _p) in enumerate(outline):
        while stack and outline[stack[-1]][0] >= lv:
            stack.pop()
        parent.append(stack[-1] if stack else None)
        stack.append(j)
    kids = {None: [j for j in range(len(outline)) if parent[j] is None]}
    for j in range(len(outline)):
        kids[j] = [k for k in range(len(outline)) if parent[k] == j]
    top = kids[None]
    objs[root] = b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>" % (ids[top[0]], ids[top[-1]], len(top))
    for j, (_lv, title, pg) in enumerate(outline):
        sibs = kids[parent[j]]
        pos = sibs.index(j)
        d = b"<< /Title (%s) /Parent %d 0 R /Dest [%d 0 R /Fit]" % (
            title.encode("latin-1"), root if parent[j] is None else ids[parent[j]], page_ids[pg])
        if pos > 0:
            d += b" /Prev %d 0 R" % ids[sibs[pos - 1]]
        if pos < len(sibs) - 1:
            d += b" /Next %d 0 R" % ids[sibs[pos + 1]]
        if kids[j]:
            d += b" /First %d 0 R /Last %d 0 R /Count %d" % (ids[kids[j][0]], ids[kids[j][-1]], len(kids[j]))
        objs[ids[j]] = d + b" >>"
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


# --- helpers ----------------------------------------------------------------------------------------

@pytest.fixture
def root(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    r = tmp_path / "books"
    (r / "campaigns").mkdir(parents=True)
    db.update_settings({"library_path": str(r)})
    return r


def add(root, name: str, data: bytes) -> str:
    (root / "campaigns" / name).write_bytes(data)
    return f"campaigns/{name}"


def chapters(rel: str) -> list[dict]:
    with library._connect() as conn:
        bid = conn.execute("SELECT id FROM books WHERE rel_path=?", (rel,)).fetchone()["id"]
        return [dict(r) for r in conn.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY idx", (bid,))]


def book(rel: str) -> dict:
    with library._connect() as conn:
        return dict(conn.execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone())


def titles(rel: str) -> list[str]:
    return [c["title"] for c in chapters(rel)]


def plain_pages(n: int) -> list[list[str]]:
    return [page(f"Page {i + 1}") for i in range(n)]


# --- outline shapes ---------------------------------------------------------------------------------

def test_library_chapters_a_wrapper_entry_is_unwrapped_to_its_children(root):
    pages = plain_pages(24)
    rel = add(root, "wrapper.pdf", make_nested_pdf(pages, [
        (0, "The Sunken Keep", 0),
        (1, "Chapter 1: The Causeway", 0), (1, "Chapter 2: The Gatehouse", 6),
        (1, "Chapter 3: The Cisterns", 12), (1, "Chapter 4: The Throne", 18)]))
    library.index_library(root)
    assert titles(rel) == ["Chapter 1: The Causeway", "Chapter 2: The Gatehouse", "Chapter 3: The Cisterns",
                           "Chapter 4: The Throne"]
    assert [(c["start_page"], c["end_page"]) for c in chapters(rel)] == [(1, 6), (7, 12), (13, 18), (19, 24)]
    assert book(rel)["has_outline"] == 1


def test_library_chapters_a_wrapper_beside_front_and_back_matter_is_unwrapped_too(root):
    pages = plain_pages(30)
    rel = add(root, "wrapper2.pdf", make_nested_pdf(pages, [
        (0, "Cover", 0), (0, "The Sunken Keep", 1),
        (1, "Introduction", 1), (1, "The Causeway", 5), (1, "The Gatehouse", 10), (1, "The Cisterns", 15),
        (1, "The Throne", 20), (1, "Aftermath", 25), (0, "Index", 29)]))
    library.index_library(root)
    assert titles(rel) == ["Cover", "Introduction", "The Causeway", "The Gatehouse", "The Cisterns", "The Throne",
                           "Aftermath", "Index"]


def test_library_chapters_a_bookmark_per_page_outline_falls_back_to_text_headings(root):
    pages = plain_pages(24)
    pages[0] = page("p1", "Chapter 1: The Arrival")
    pages[8] = page("p9", "Chapter 2: The Market")
    pages[16] = page("p17", "Chapter 3: The Tower")
    rel = add(root, "perpage.pdf", make_nested_pdf(pages, [(0, f"Page {i + 1}", i) for i in range(24)]))
    library.index_library(root)
    assert titles(rel) == ["Chapter 1: The Arrival", "Chapter 2: The Market", "Chapter 3: The Tower"]
    assert book(rel)["has_outline"] == 0


def test_library_chapters_numeric_and_one_page_outlines_with_no_headings_give_one_chapter(root):
    pages = plain_pages(30)
    numeric = add(root, "numbers.pdf", make_nested_pdf(pages, [(0, str(i + 1), i * 3) for i in range(10)]))
    rooms = add(root, "rooms.pdf", make_nested_pdf(pages, [(0, f"Room {chr(65 + i % 26)}{i}", i) for i in range(30)]))
    library.index_library(root)
    for rel in (numeric, rooms):
        assert chapters(rel) == [] and book(rel)["chapter_count"] == 0
        out = lk.chapter_outline(rel)
        assert [(c["start_page"], c["end_page"]) for c in out] == [(1, 30)]       # the whole book is one chapter


def test_library_chapters_flat_numbered_outline_with_front_matter(root):
    pages = plain_pages(20)
    rel = add(root, "flat.pdf", make_nested_pdf(pages, [
        (0, "Cover", 0), (0, "Credits", 1), (0, "Contents", 2),
        (0, "Chapter 1: The Gate", 3), (0, "Chapter 2: The Stair", 8),
        (0, "Chapter 3: The Vault", 13), (0, "Chapter 4: The Light", 17)]))
    library.index_library(root)
    assert len(chapters(rel)) == 7
    out = lk.chapter_outline(rel)
    assert [c["matter"] for c in out] == ["front", "front", "front", None, None, None, None]
    assert lk.first_content(out) == 4


def test_library_chapters_chapters_at_depth_two_are_chosen_over_the_parts_above(root):
    pages = plain_pages(30)
    rel = add(root, "nested.pdf", make_nested_pdf(pages, [
        (0, "Cover", 0),
        (0, "Part One: The Coast", 2),
        (1, "Chapter 1: Landfall", 2), (1, "Chapter 2: The Dunes", 7), (1, "Chapter 3: The Hermit", 12),
        (0, "Part Two: The Hills", 15),
        (1, "Chapter 4: The Pass", 15), (1, "Chapter 5: The Fort", 21),
        (0, "Appendix: Monsters", 27)]))
    library.index_library(root)
    assert titles(rel) == ["Cover", "Chapter 1: Landfall", "Chapter 2: The Dunes", "Chapter 3: The Hermit",
                           "Chapter 4: The Pass", "Chapter 5: The Fort", "Appendix: Monsters"]
    out = lk.chapter_outline(rel)
    assert [c["matter"] for c in out] == ["front", None, None, None, None, None, "back"]


def test_library_chapters_unnamed_top_level_with_a_plausible_count_is_kept(root):
    pages = plain_pages(30)
    rel = add(root, "plain_top.pdf", make_nested_pdf(pages, [
        (0, "The Arrival", 0), (0, "The Market", 6), (0, "The Tower", 12), (0, "The Crypt", 18), (0, "The End", 24)]))
    library.index_library(root)
    assert len(chapters(rel)) == 5


# --- no outline: headings in the page text -----------------------------------------------------------

def test_library_chapters_text_headings_skip_a_running_header_and_repeats(root):
    pages = []
    for i in range(18):
        pages.append(page(f"Body {i + 1}", "THE SUNKEN VAULT", str(i + 1)))      # a running header and a page number
    pages[0] = ["THE SUNKEN VAULT", "1", "Chapter 1: The Descent", TEXT, TEXT]
    for i in range(6, 12):                                                       # chapter 2 repeats its heading as a header
        pages[i] = ["Chapter 2: The Flooded Hall", str(i + 1), TEXT, TEXT]
    pages[12] = ["THE SUNKEN VAULT", "13", "CHAPTER THREE", "The Drowned Throne", TEXT, TEXT]   # title on the next line
    rel = add(root, "noline.pdf", make_pdf(pages))
    library.index_library(root)
    assert [(c["title"], c["start_page"], c["end_page"]) for c in chapters(rel)] == [
        ("Chapter 1: The Descent", 1, 6), ("Chapter 2: The Flooded Hall", 7, 12),
        ("Chapter Three: The Drowned Throne", 13, 18)]
    assert book(rel)["has_outline"] == 0


def test_library_chapters_a_header_on_most_pages_is_not_a_chapter():
    first = [(i, f"Part 1\nThe road goes on, page {i}.") for i in range(1, 13)]
    first[4] = (5, "Part 2\nThe pass.")
    assert library.detect_headings(first) == [("Part 2", 5)]       # "Part 1" is on every page: a header
    heads = library.detect_headings([(1, "EPISODE 1\nThe Hook"), (4, "Act II\nSomething"), (9, "Part 3 of the plan is simple.")])
    assert [t for t, _ in heads][:2] == ["Episode 1: The Hook", "Act II: Something"]


def test_library_chapters_short_stray_headings_merge_into_the_previous_chapter(root):
    pages = plain_pages(16)
    pages[0] = page("a", "Chapter 1: The Road")
    pages[4] = page("b", "Part 9: A Short Aside")             # one page, out of sequence: not a chapter
    pages[5] = page("c", "Chapter 2: The Ford")
    pages[9] = page("d", "Chapter 3: The Town")
    pages[15] = page("e", "Chapter 9: Lost Page")             # a single last page, out of sequence
    rel = add(root, "short.pdf", make_pdf(pages))
    library.index_library(root)
    got = [(c["start_page"], c["end_page"]) for c in chapters(rel)]
    assert got == [(1, 5), (6, 9), (10, 16)]


def test_library_chapters_one_page_chapters_that_number_on_are_kept(root):
    pages = [page("x", f"Chapter {i}: Short {i}") for i in range(1, 5)]
    rel = add(root, "brief.pdf", make_pdf(pages))
    library.index_library(root)
    assert len(chapters(rel)) == 4


# --- level phrases ----------------------------------------------------------------------------------

def test_library_chapters_levels_come_from_the_whole_chapter_and_fill_the_book_range(root):
    pages = plain_pages(48)                                         # 13 pages of preface say nothing about levels
    pages[14] = page("b", "An adventure for levels 2-3.")           # chapter 1: in its first pages
    pages[33] = page("c", "Hearts of oak: the party should be characters of 6th level by now.")   # chapter 2: deep inside
    pages[40] = page("d", "Level 5")                                  # chapter 3: a bare line is not a level range
    rel = add(root, "levels.pdf", make_nested_pdf(pages, [
        (0, "Chapter 1: The Edge", 13), (0, "Chapter 2: The Middle", 24), (0, "Chapter 3: The Heart", 36)]))
    library.index_library(root)
    ch = chapters(rel)
    assert [(c["level_min"], c["level_max"]) for c in ch] == [(2, 3), (6, 6), (6, 6)]   # the last chapter states none: estimated
    b = book(rel)
    assert (b["level_min"], b["level_max"]) == (2, 6)                # the union of the chapters' ranges


# --- rebuilding from stored pages -------------------------------------------------------------------

def test_library_chapters_rebuild_from_stored_pages_once_without_reading_the_text(root, monkeypatch):
    pages = plain_pages(24)
    rel = add(root, "old.pdf", make_nested_pdf(pages, [
        (0, "The Sunken Keep", 0),
        (1, "Chapter 1: A", 0), (1, "Chapter 2: B", 8), (1, "Chapter 3: C", 16)]))
    library.index_library(root)
    with library._connect() as conn:          # what the old rule left: the wrapper as the only chapter, no version
        conn.execute("DELETE FROM chapters")
        conn.execute("INSERT INTO chapters (book_id, idx, title, start_page, end_page) "
                     "SELECT id, 1, 'The Sunken Keep', 1, 24 FROM books")
        conn.execute("UPDATE books SET chapter_count=1, chapters_ver=0")
    reads = []
    real = library._page_text
    monkeypatch.setattr(library, "_page_text", lambda doc, i: reads.append(i) or real(doc, i))
    opened = []
    real_open = library._open_pdf
    monkeypatch.setattr(library, "_open_pdf", lambda p: opened.append(p) or real_open(p))
    counts = library.index_library(root)
    assert titles(rel) == ["Chapter 1: A", "Chapter 2: B", "Chapter 3: C"]
    assert book(rel)["chapters_ver"] == library.CHAPTERS_VERSION and book(rel)["chapter_count"] == 3
    assert counts["skipped"] == 1 and reads == [] and len(opened) == 1        # outline only: no page re-read
    library.index_library(root)
    assert len(opened) == 1                                                  # and it is done only once


def test_library_chapters_reindex_applies_the_new_rule(root):
    rel = add(root, "re.pdf", make_nested_pdf(plain_pages(12), [
        (0, "Whole Book", 0), (1, "Chapter 1: A", 0), (1, "Chapter 2: B", 6)]))
    library.index_library(root, reindex=True)
    assert titles(rel) == ["Chapter 1: A", "Chapter 2: B"]


# --- a campaign survives a re-chaptering ----------------------------------------------------------------

def test_library_chapters_a_campaigns_chapter_follows_its_start_page_after_re_chaptering(root):
    rel = "campaigns/saga.pdf"
    pages = plain_pages(30)
    (root / "campaigns" / "saga.pdf").write_bytes(make_nested_pdf(pages, [
        (0, "Part One", 0), (0, "Part Two", 10), (0, "Part Three", 20)]))
    library.index_library(root)
    book_row = next(b for b in lk.books("adventure") if b["path"] == rel)
    old = lk.chapter_outline(rel)
    assert len(old) == 3
    record = cl.new_record(book_row, 2, old[1]["title"], old[1]["start_page"])        # playing "Part Two" (page 11)
    record["start_chapter"] = 3
    record["start_page"] = old[2]["start_page"]
    assert cl.resolve(record) == record                                             # nothing changed: unchanged

    # the book is re-chaptered: a wrapper now holds named chapters of six pages, so the numbers all shift
    (root / "campaigns" / "saga.pdf").write_bytes(make_nested_pdf(pages, [
        (0, "The Saga", 0),
        (1, "Chapter 1: A", 0), (1, "Chapter 2: B", 6), (1, "Chapter 3: C", 12), (1, "Chapter 4: D", 18),
        (1, "Chapter 5: E", 24)]))
    library.index_library(root, reindex=True)
    new = lk.chapter_outline(rel)
    assert len(new) == 5
    fixed = cl.resolve(record)
    assert (fixed["chapter"], fixed["chapter_title"]) == (2, "Chapter 2: B")     # page 11 is now in chapter 2 (7-12)
    assert fixed["start_chapter"] == 4                                          # page 21 -> chapter 4 (19-24)
    assert record["chapter"] == 2 and record["start_chapter"] == 3             # the stored record is untouched

    # a record made before pages were kept is found again by its title, or left alone
    legacy = {k: v for k, v in record.items() if k not in ("chapter_page", "start_page")}
    legacy.update(chapter=3, chapter_title="Chapter 3: C", start_chapter=1)
    assert cl.resolve(legacy)["chapter"] == 3
    legacy.update(chapter=2, chapter_title="Part Two")
    assert cl.resolve(legacy)["chapter"] == 2                                  # no match: kept as it is


def test_library_chapters_resolve_ignores_a_campaign_with_no_adventure_or_no_book(root):
    assert cl.resolve(None) is None
    gone = {"book": "campaigns/nope.pdf", "chapter": 4, "chapter_title": "X", "chapter_page": 9, "start_chapter": 1}
    assert cl.resolve(gone) == gone


# --- review fixes ---------------------------------------------------------------------------------------

def test_library_chapters_parts_that_share_the_book_are_not_a_wrapper_and_all_their_children_are_chapters(root):
    pages = plain_pages(30)
    rel = add(root, "parts.pdf", make_nested_pdf(pages, [
        (0, "Part One", 0), (1, "The Mill", 0), (1, "The Fort", 5),
        (0, "Part Two", 10), (1, "The Mine", 10), (1, "The Keep", 15),
        (0, "Part Three", 20), (1, "The Pass", 20), (1, "The Tower", 25)]))
    library.index_library(root)
    assert titles(rel) == ["The Mill", "The Fort", "The Mine", "The Keep", "The Pass", "The Tower"]


def test_library_chapters_a_failed_rebuild_keeps_the_chapters_and_is_not_retried(root, monkeypatch):
    rel = add(root, "boom.pdf", make_nested_pdf(plain_pages(24), [
        (0, "Chapter 1: A", 0), (0, "Chapter 2: B", 8), (0, "Chapter 3: C", 16)]))
    library.index_library(root)
    with library._connect() as conn:
        conn.execute("UPDATE books SET chapters_ver=0")
    before = chapters(rel)
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise RuntimeError("odd book")
    monkeypatch.setattr(library, "_chapter_levels", boom)        # runs after the chapters were deleted
    library.index_library(root)
    assert calls and chapters(rel) == before                     # the delete was rolled back
    b = book(rel)
    assert b["status"] == "indexed" and b["chapters_ver"] == library.CHAPTERS_VERSION
    assert "RuntimeError" in b["reason"] and "odd book" not in b["reason"]
    n = len(calls)
    library.index_library(root)
    assert len(calls) == n                                       # not retried every run


def test_library_chapters_the_level_nearest_the_chapter_start_wins_over_a_later_sidebar():
    text = "x " * 400 + "Hearts of oak: characters of 4th level are ideal.\n" + "y " * 300 + "A sidebar for levels 9-11."
    assert library.find_levels(text, strict=True) == (4, 4)
    assert library.find_levels("A sidebar for levels 9-11. " + "z " * 50 + "characters of 4th level", strict=True) == (9, 11)


def test_library_chapters_a_single_letter_part_is_not_a_heading_but_an_appendix_letter_is():
    assert library._heading_at(["Part a of the plan is to wait"], 0) is None
    assert library._heading_at(["Part B"], 0) is None
    assert library._heading_at(["Appendix A: Monsters"], 0)[2] == "Appendix A: Monsters"
    assert library._heading_at(["Part 2: The Fort"], 0)[2] == "Part 2: The Fort"


def test_library_chapters_resolve_remaps_the_start_chapter_of_a_legacy_record_and_a_page_between_chapters(root):
    pages = plain_pages(30)
    rel = "campaigns/leg.pdf"
    (root / "campaigns" / "leg.pdf").write_bytes(make_nested_pdf(pages, [
        (0, "Chapter 1: A", 0), (0, "Chapter 2: B", 6), (0, "Chapter 3: C", 12), (0, "Chapter 4: D", 18)]))
    library.index_library(root)
    legacy = {"book": rel, "title": "Leg", "chapter": 1, "chapter_title": "Chapter 3: C", "start_chapter": 1,
              "used": [], "finished_adventures": []}
    fixed = cl.resolve(legacy)
    assert (fixed["chapter"], fixed["start_chapter"]) == (3, 3)           # the story began where it is
    later = {**legacy, "chapter": 2, "chapter_title": "Chapter 4: D", "start_chapter": 1}
    assert cl.resolve(later)["start_chapter"] == 3                         # shifted by the same two chapters
    off = {"book": rel, "title": "Leg", "chapter": 9, "chapter_title": "X", "chapter_page": 100,
           "start_chapter": 9, "start_page": 100}
    r = cl.resolve(off)
    assert (r["chapter"], r["start_chapter"]) == (4, 4)                   # past the last page: the nearest chapter below
