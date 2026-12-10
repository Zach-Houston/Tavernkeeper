"""Every playable chapter of an adventure with a level range knows the level it expects.

Small original sample books written by this file; no real book is used and nothing talks to Ollama.
"""

import pytest

from app import adventure_chain as chain, campaign_library as cl, db, library, library_lookup as lk
from tests.test_library_index import make_pdf

FILLER = "The wind moved over the hills and the road wound on past the fields and the stone walls. "


def para(*sentences: str) -> list[str]:
    words = (" ".join(sentences) + " " + FILLER * 3).split()
    return [" ".join(words[i:i + 12]) for i in range(0, len(words), 12)]


def book_pdf(first_line: str, stated: dict[int, str] | None = None, chapters: int = 6) -> bytes:
    """A credits page, then `chapters` chapters of two pages each; `stated` puts a sentence on a chapter's opening."""
    pages = [para(first_line)]
    outline = [("Credits", 0)]
    for n in range(1, chapters + 1):
        outline.append((f"Chapter {n}: The Place {n}", len(pages)))
        pages.append(para(f"Chapter {n}. " + (stated or {}).get(n, "The party walks on.")))
        pages.append(para(f"More of chapter {n} happens at the old mill by the weir."))
    return make_pdf(pages, outline)


@pytest.fixture
def root(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    db.update_settings({"library_path": str(root), "auto_checks": False})
    return root


def add(root, name, data):
    (root / "campaigns" / name).write_bytes(data)
    library.index_library(root)
    return f"campaigns/{name}"


def chapter_rows(rel):
    with library._connect() as conn:
        b = conn.execute("SELECT id FROM books WHERE rel_path=?", (rel,)).fetchone()
        return [dict(r) for r in conn.execute("SELECT * FROM chapters WHERE book_id=? ORDER BY idx", (b["id"],))]


# --- the phrasings ----------------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("A tale for levels 3–5.", (3, 5)),
    ("A tale for levels 3‑5.", (3, 5)),             # a non-breaking hyphen
    ("Written for levels 3rd to 5th.", (3, 5)),
    ("Suitable for level 4 characters.", (4, 4)),
    ("The characters should be 3rd level to take this on.", (3, 3)),
    ("The party should be at least 5th level to attempt the tower.", (5, 5)),
    ("The characters are level 6 when they arrive.", (6, 6)),
    ("Recommended: APL 4.", (4, 4)),
    ("Average party level is 7.", (7, 7)),
    ("For four characters of 2nd level.", (2, 2)),
])
def test_library_levels_find_the_common_phrasings(text, expected):
    assert library.find_levels(text) == expected


@pytest.mark.parametrize("text", [
    "The wizard casts a 3rd-level spell and a level 2 spell slot is spent.",
    "The stairs lead to level 3 of the dungeon, where a challenge rating 5 troll waits.",
    "The characters should be careful of the pit; the monster should be 3rd level in power? no.",
    "Each of the characters has a level in fighter. The party wins at level",
    "A 5th-level spell scroll lies here, worth 500 gp.",
])
def test_library_levels_do_not_hit_spell_levels_dungeon_levels_or_monsters(text):
    assert library.find_levels(text) is None
    assert library.find_levels(text, strict=True) is None


# --- spreading the range ----------------------------------------------------------------------------

def test_library_levels_spread_is_whole_monotonic_and_inside_the_range():
    assert library._spread(5, 1, 5, {}) == [1, 2, 3, 4, 5]
    assert library._spread(1, 3, 7, {}) == [3]
    assert library._spread(2, 1, 10, {}) == [1, 10]
    out = library._spread(8, 2, 4, {})
    assert out[0] == 2 and out[-1] == 4 and out == sorted(out) and set(out) <= {2, 3, 4}
    pinned = library._spread(6, 1, 6, {2: 5})
    assert pinned[2] == 5 and pinned == sorted(pinned) and pinned[0] == 1 and pinned[-1] == 6
    assert library._spread(4, 3, 5, {0: 9})[0] == 5            # a stated level is clamped to the range


# --- the index --------------------------------------------------------------------------------------

def test_library_levels_every_playable_chapter_gets_a_level_and_its_source(root):
    rel = add(root, "tale.pdf", book_pdf("An adventure for characters of 1st to 5th level.",
                                         {3: "Suitable for 3rd-level characters."}))
    rows = chapter_rows(rel)
    assert len(rows) == 7 and [r["idx"] for r in rows] == list(range(1, 8))
    credits, play = rows[0], rows[1:]
    assert credits["level_src"] == "stated"                  # (the credits page carries the range statement)
    assert [r["level_src"] for r in play] == ["estimated", "estimated", "stated", "estimated", "estimated", "estimated"]
    mins = [r["level_min"] for r in play]
    assert mins == sorted(mins) and mins[0] == 1 and mins[2] == 3 and mins[-1] == 5
    assert all(1 <= r["level_min"] <= r["level_max"] <= 5 for r in play)
    assert play[2]["level_max"] == 3                          # the stated range is kept as written
    with library._connect() as conn:
        b = conn.execute("SELECT level_min, level_max FROM books").fetchone()
    assert (b["level_min"], b["level_max"]) == (1, 5)
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert (st["chapters_stated"], st["chapters_estimated"]) == (2, 5)


def test_library_levels_a_book_with_no_range_keeps_none(root):
    rel = add(root, "plain.pdf", book_pdf("A tale of a mill by a weir."))
    assert all(r["level_min"] is None and r["level_src"] is None for r in chapter_rows(rel))
    info = lk.level_info(rel)
    assert info["level_min"] is None
    assert chain.level_note(info, 2, 3) == "The hero is level 3. This chapter states no level range."


def test_library_levels_a_book_without_a_front_range_uses_the_union_of_stated_chapters(root):
    rel = add(root, "union.pdf", book_pdf("A tale of a mill.", {7: "For 3rd-level characters.",
                                                                 8: "For 5th-level characters."}, chapters=8))
    rows = chapter_rows(rel)[1:]
    assert [r["level_src"] for r in rows] == ["estimated"] * 6 + ["stated", "stated"]
    mins = [r["level_min"] for r in rows]
    assert mins == sorted(mins) and mins[0] == 3 and mins[6:] == [3, 5]
    with library._connect() as conn:
        b = conn.execute("SELECT level_min, level_max FROM books").fetchone()
    assert (b["level_min"], b["level_max"]) == (3, 5)


# --- the levels-only rebuild --------------------------------------------------------------------------

def test_library_levels_an_older_index_gets_levels_once_with_the_chapters_untouched(root, monkeypatch):
    rel = add(root, "tale.pdf", book_pdf("An adventure for characters of 2nd to 4th level."))
    before = [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in chapter_rows(rel)]
    with library._connect() as conn:          # an index made by chapters version 2: chapter levels only where stated
        conn.execute("UPDATE chapters SET level_min=NULL, level_max=NULL, level_src=NULL")
        conn.execute("UPDATE books SET chapters_ver=2")
    opened = []
    monkeypatch.setattr(library, "_open_pdf", lambda p: opened.append(p) or (_ for _ in ()).throw(AssertionError("no PDF")))
    library.index_library(root)
    assert opened == []                                        # no PDF read at all
    rows = chapter_rows(rel)
    assert [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in rows] == before
    assert [r["level_src"] for r in rows] == ["stated"] + ["estimated"] * 6
    with library._connect() as conn:
        assert conn.execute("SELECT chapters_ver FROM books").fetchone()[0] == library.CHAPTERS_VERSION


def test_library_levels_the_current_chapter_still_points_at_the_same_chapter_after_the_rebuild(root):
    rel = add(root, "tale.pdf", book_pdf("An adventure for characters of 2nd to 4th level."))
    before = {c["chapter"]: c["title"] for c in lk.chapter_outline(rel)}
    with library._connect() as conn:
        conn.execute("UPDATE books SET chapters_ver=2")
    library.index_library(root)
    assert {c["chapter"]: c["title"] for c in lk.chapter_outline(rel)} == before


# --- using it --------------------------------------------------------------------------------------

def test_library_levels_the_note_says_estimated_and_chaining_picks_a_chapter_by_level(root):
    rel = add(root, "tale.pdf", book_pdf("An adventure for characters of 1st to 5th level.",
                                         {3: "Suitable for 3rd-level characters."}))
    info = lk.level_info(rel)
    note = chain.level_note(info, 2, 1)                        # chapter 2 is the first playable: estimated
    assert "written for level 1 (estimated from the adventure's range of levels 1-5)" in note
    assert "estimated" not in chain.level_note(info, 4, 3) and "levels 3-3" not in chain.level_note(info, 4, 3)
    assert chain.level_note(info, 4, 3).startswith("This chapter is written for level 3; the hero is level 3.")
    assert cl._chapter_source(info, 4) == "stated" and cl._chapter_source(info, 2) == "estimated"
    assert cl._chapter_source(info, 1) == "stated"             # the credits page carries the range statement
    entry = chain.entry_chapter(rel, 5)                        # a level-5 hero joins at a later chapter
    assert entry is not None and entry["chapter"] > 4 and not entry["first"]
    first = chain.entry_chapter(rel, 1)
    assert first is not None and first["first"] and first["chapter"] == 2
