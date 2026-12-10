"""Checked adventure outlines (library-outlines.json) are used over the app's own chapter parse.

Small original sample books and original outline JSON written by this file; no real book, outline or index is used,
and nothing talks to Ollama.
"""

import json
import os

import pytest

from app import adventure_chain as chain, campaign_library as cl, library, library_lookup as lk, library_outlines as lo
from tests.test_library_index import make_pdf
from tests.test_library_levels import add, book_pdf, chapter_rows, root  # noqa: F401


def outlines_file():
    return lo.outlines_path()


def entry(rel, size, pages, chapters, **kw):
    return {"match": {"rel_path": rel, "size": size, "pages": pages}, "structure": "campaign", "start_chapter": 2,
            "chapters": chapters, **kw}


def write(books, bump=0):
    p = outlines_file()
    p.write_text(json.dumps({"version": 1, "books": books}), encoding="utf-8")
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + bump))      # a changed file always has a new stamp in these tests


def sample_chapters(second_levels=(2, 3)):
    return [
        {"idx": 1, "title": "Prologue Pages", "start_page": 1, "end_page": 2, "playable": False},
        {"idx": 2, "title": "Part 1: The Hollow Weir", "start_page": 3, "end_page": 6, "level_min": 1, "level_max": 1,
         "playable": True},
        {"idx": 3, "title": "Part 2: The Sunken Mill", "start_page": 7, "end_page": 11,
         "level_min": second_levels[0], "level_max": second_levels[1], "playable": True},
        {"idx": 4, "title": "Notes Appendix", "start_page": 12, "end_page": 13, "playable": False},
    ]


def info_of(rel):
    with library._connect() as conn:
        b = dict(conn.execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone())
    return b


def indexed(root, name="tale.pdf", data=None):
    rel = add(root, name, data or book_pdf("A tale of a mill.", chapters=6))
    b = info_of(rel)
    return rel, b["size"], b["pages"]


# --- load, validate, skip ---------------------------------------------------------------------------------

def test_library_outlines_a_missing_or_broken_file_gives_none_and_never_crashes(root):
    assert lo.load() == ({}, [])
    outlines_file().write_text("not json at all {", encoding="utf-8")
    entries, why = lo.load()
    assert entries == {} and why
    outlines_file().write_text(json.dumps({"books": "nope"}), encoding="utf-8")
    assert lo.load()[0] == {}
    rel, size, pages = indexed(root)
    assert library.status()["outlines"] == 0
    assert chapter_rows(rel)[0]["title"] == "Credits"


def test_library_outlines_bad_entries_are_skipped_with_a_reason_and_good_ones_kept(root):
    good = entry("campaigns/a.pdf", 10, 13, sample_chapters())
    bad = [
        entry("campaigns/b.pdf", 10, 13, []),                                                     # no chapters
        entry("campaigns/c.pdf", 10, 13, sample_chapters(), start_chapter=1),                      # start not playable
        entry("campaigns/d.pdf", 10, 13, sample_chapters(), start_chapter=99),
        entry("campaigns/e.pdf", 10, 5, sample_chapters()),                                       # pages beyond the book
        entry("campaigns/f.pdf", 10, 13, sample_chapters(second_levels=(3, 25))),                 # level out of 1-20
        entry("campaigns/g.pdf", 10, 13, sample_chapters(second_levels=(5, 3))),                  # reversed
        entry("campaigns/h.pdf", 10, 13, list(reversed(sample_chapters()))),                      # idx out of order
        entry("campaigns/i.pdf", 10, 13, [{**sample_chapters()[1], "start_page": 9, "end_page": 4}]),
        entry("campaigns/j.pdf", 10, 13, sample_chapters(), structure="saga"),
        entry("campaigns/a.pdf", 10, 13, sample_chapters()),                                      # listed twice
        {"match": {"rel_path": 5}}, "text",
    ]
    write([good, *bad])
    entries, reasons = lo.load()
    assert list(entries) == ["campaigns/a.pdf"]
    assert len(reasons) == len(bad)
    assert all(r.startswith("entry ") and "skipped" in r for r in reasons)
    assert not any("Hollow" in r or "Weir" in r for r in reasons)          # reasons carry no titles


# --- apply ------------------------------------------------------------------------------------------------

def test_library_outlines_apply_replaces_chapters_range_and_playable_flags(root):
    rel, size, pages = indexed(root)
    assert pages == 13 and chapter_rows(rel)[1]["title"].startswith("Chapter 1")
    write([entry(rel, size, pages, sample_chapters(), level_min=1, level_max=3)])
    rows = chapter_rows(rel)                                         # applied on the next open of the index
    assert [r["title"] for r in rows] == [c["title"] for c in sample_chapters()]
    assert [(r["start_page"], r["end_page"]) for r in rows] == [(1, 2), (3, 6), (7, 11), (12, 13)]
    assert [r["level_src"] for r in rows] == [None, "outline", "outline", None]
    assert [r["playable"] for r in rows] == [0, 1, 1, 0]
    b = info_of(rel)
    assert (b["level_min"], b["level_max"], b["level_src"], b["outline"], b["outline_start"]) == (1, 3, "outline", 1, 2)
    out = lk.chapter_outline(rel)
    assert [c["matter"] for c in out] == ["front", None, None, "back"]
    assert lk.first_content(out) == 2
    info = lk.level_info(rel)
    assert info["level_src"] == "outline" and cl._chapter_source(info, 3) == "outline"
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert st["checked_outline"] is True and st["chapters"] == 2 and library.status()["outlines"] == 1
    assert "Hollow" not in json.dumps(library.status())              # no chapter titles in the status


def test_library_outlines_the_start_chapter_decides_where_a_campaign_begins(root):
    rel, size, pages = indexed(root)
    ch = sample_chapters()
    write([entry(rel, size, pages, ch, level_min=1, level_max=3, start_chapter=3)])
    assert lk.first_content(lk.chapter_outline(rel)) == 3
    book, outline, target = cl.adventure_or_error(rel)
    assert target["chapter"] == 3
    got = chain.entry_chapter(rel, 2)
    assert got["chapter"] == 3 and got["first"] is True


def test_library_outlines_an_anthology_starts_at_the_chapter_that_fits_the_hero(root):
    rel, size, pages = indexed(root)
    ch = [
        {"idx": 1, "title": "Contents Page", "start_page": 1, "end_page": 2, "playable": False},
        {"idx": 2, "title": "Tale One", "start_page": 3, "end_page": 6, "level_min": 1, "level_max": 2, "playable": True},
        {"idx": 3, "title": "Tale Two", "start_page": 7, "end_page": 9, "level_min": 5, "level_max": 6, "playable": True},
        {"idx": 4, "title": "Tale Three", "start_page": 10, "end_page": 13, "level_min": 9, "level_max": 10,
         "playable": True},
    ]
    write([entry(rel, size, pages, ch, structure="anthology", start_chapter=2, level_min=1, level_max=10)])
    out = lk.chapter_outline(rel)
    assert lk.first_content(out, 5) == 3 and lk.first_content(out, 9) == 4
    assert lk.first_content(out, 3) == 2 and lk.first_content(out, 1) == 2       # nothing fits: the lowest
    assert lk.first_content(out, 15) == 2
    assert cl.adventure_or_error(rel, None, 6)[2]["chapter"] == 3
    assert chain.entry_chapter(rel, 5)["chapter"] == 3
    assert chain.entry_chapter(rel, 9)["chapter"] == 4


def test_library_outlines_next_chapter_and_moves_skip_the_unplayable_ones(root):
    rel, size, pages = indexed(root)
    write([entry(rel, size, pages, sample_chapters(), level_min=1, level_max=3)])
    content = cl._content(lk.chapter_outline(rel))
    assert [c["chapter"] for c in content] == [2, 3]
    assert cl.next_chapter(content, content[1]) is None                  # the notes after it are not a chapter
    assert cl._span(lk.chapter_outline(rel)) == "2 to 3"


def test_library_outlines_a_changed_file_falls_back_to_the_apps_own_parse(root):
    rel, size, pages = indexed(root)
    write([entry(rel, size + 1, pages, sample_chapters())])             # wrong size: not this file
    assert chapter_rows(rel)[0]["title"] == "Credits" and info_of(rel)["outline"] == 0
    write([entry(rel, size, pages + 1, sample_chapters())], bump=1)    # wrong page count
    assert chapter_rows(rel)[0]["title"] == "Credits"
    write([entry(rel, size, pages, sample_chapters())], bump=2)
    assert chapter_rows(rel)[0]["title"] == "Prologue Pages"
    # the book itself changes on disk and is read again: the old outline no longer matches it
    (root / "campaigns" / "tale.pdf").write_bytes(book_pdf("A different tale of a mill.", chapters=7))
    library.index_library(root)
    rows = chapter_rows(rel)
    assert rows[0]["title"] == "Credits" and info_of(rel)["outline"] == 0 and len(rows) == 8


def test_library_outlines_reapply_when_the_file_changes_and_restore_when_it_goes(root):
    rel, size, pages = indexed(root)
    own = [(r["title"], r["start_page"]) for r in chapter_rows(rel)]
    write([entry(rel, size, pages, sample_chapters((2, 3)), level_min=1, level_max=3)])
    assert chapter_rows(rel)[2]["level_min"] == 2
    write([entry(rel, size, pages, sample_chapters((4, 6)), level_min=1, level_max=6)], bump=5)
    rows = chapter_rows(rel)
    assert (rows[2]["level_min"], rows[2]["level_max"]) == (4, 6) and info_of(rel)["level_max"] == 6
    assert info_of(rel)["outline"] == 1
    outlines_file().unlink()                                           # no file: the app's own parse comes back
    assert [(r["title"], r["start_page"]) for r in chapter_rows(rel)] == own
    assert info_of(rel)["outline"] == 0 and library.status()["outlines"] == 0


def test_library_outlines_survive_a_rechaptering_and_reindexing_of_the_book(root):
    rel, size, pages = indexed(root)
    write([entry(rel, size, pages, sample_chapters(), level_min=1, level_max=3)])
    assert chapter_rows(rel)[0]["title"] == "Prologue Pages"
    with library._connect() as conn:
        conn.execute("UPDATE books SET chapters_ver=1")                 # an older chapter rule: rebuilt from pages
    library.index_library(root)
    assert chapter_rows(rel)[1]["title"] == "Part 1: The Hollow Weir" and info_of(rel)["outline"] == 1
    library.index_library(root, reindex=True, only=rel)                # read again from the PDF
    assert chapter_rows(rel)[1]["title"] == "Part 1: The Hollow Weir" and info_of(rel)["level_src"] == "outline"
    outlines_file().unlink()
    assert chapter_rows(rel)[0]["title"] == "Credits"                  # and the fresh own parse is what comes back


def test_library_outlines_a_book_without_an_entry_keeps_the_apps_own_parse(root):
    rel, size, pages = indexed(root)
    other = add(root, "other.pdf", book_pdf("Another tale.", chapters=3))
    write([entry(rel, size, pages, sample_chapters())])
    assert chapter_rows(other)[0]["title"] == "Credits" and info_of(other)["outline"] == 0
    st = {x["path"]: x for x in library.status()["books"]}
    assert st[rel]["checked_outline"] and not st[other]["checked_outline"]


# --- the heading-parse fix (books without an outline) --------------------------------------------------------

@pytest.mark.parametrize("line,number", [
    ("PartI: The Hollow Weir", 1), ("PartII", 2), ("Part I", 1), ("PART 1", 1), ("PartIV - The Last Door", 4),
    ("CHAPTER1", 1), ("Chapter1: Arrival", 1), ("Chapter One", 1), ("ChapterTwo", 2), ("CHAPTER THREE", 3),
    ("ActII", 2), ("Episode7", 7),
])
def test_library_headings_run_together_numbers_are_chapter_headings(line, number):
    h = library._heading_at([line], 0)
    assert h is not None and h[1] == number


@pytest.mark.parametrize("line", ["Partone of the road", "Actions of the guard", "Party of four", "Part Iron Keep",
                                  "Chapterhouse bells", "Partly cloudy"])
def test_library_headings_ordinary_words_are_not(line):
    assert library._heading_at([line], 0) is None


def test_library_headings_a_book_with_glued_part_headings_starts_at_part_one(root):
    pages = [["Front matter of the sample tale."], ["PartI: The Hollow Weir", "The party arrives."], ["More of it."],
             ["PartII: The Sunken Mill", "Later on."], ["More of it."], ["PartIII: The Tall Door", "At last."],
             ["More of it."]]
    rel = add(root, "glued.pdf", make_pdf(pages))
    titles = [r["title"] for r in chapter_rows(rel)]
    assert titles and titles[0].startswith("Part I") and any(t.startswith("Part III") for t in titles)
    found = library.detect_headings([(1, "PartI: The Hollow Weir"), (2, "x"), (3, "PartII: The Sunken Mill")])
    assert [t for t, _p in found] == ["Part I: The Hollow Weir", "Part II: The Sunken Mill"]
