"""An adventure that states no level gets a range estimated from the SRD monsters in its pages.

Small original sample books; no real book is used and nothing talks to Ollama.
"""

from app import adventure_chain as chain, campaign_library as cl, library, library_lookup as lk
from tests.test_library_levels import add, book_pdf, chapter_rows, root  # noqa: F401

MANY = ("Two bandit captains lead the raid, a giant spider lurks in the cellar, three dire wolves guard the gate "
        "and a cult fanatic waits.")


def book_row(rel):
    with library._connect() as conn:
        return dict(conn.execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone())


def test_library_s20_enough_monsters_give_an_estimated_range(root):
    rel = add(root, "wolves.pdf", book_pdf("A tale of a mill.", {2: MANY}, chapters=6))
    b = book_row(rel)
    assert b["level_src"] == "monsters-low" and b["level_min"] is not None
    assert 1 <= b["level_min"] <= b["level_max"] <= 20 and b["level_max"] - b["level_min"] <= 3
    rows = chapter_rows(rel)[1:]
    assert {r["level_src"] for r in rows} == {"estimated"}
    mins = [r["level_min"] for r in rows]
    assert mins == sorted(mins) and mins[0] == b["level_min"]
    info = lk.level_info(rel)
    assert info["level_src"] == "monsters-low"
    note = chain.level_note(info, 2, 1)
    assert "estimated from the adventure's monsters" in note
    assert cl._chapter_source(info, 2) == "estimated"
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert st["level_src"] == "monsters-low" and st["chapters_estimated"] == 6


def test_library_s20_too_few_monsters_keep_no_range(root):
    rel = add(root, "few.pdf", book_pdf("A tale of a mill.", {2: "A dire wolf and a dire wolf and a giant spider."},
                                        chapters=4))
    assert book_row(rel)["level_min"] is None and book_row(rel)["level_src"] is None       # 3 mentions
    one_kind = add(root, "one.pdf", book_pdf("A tale.", {2: "A dire wolf, " + "a dire wolf, " * 6}, chapters=4))
    assert book_row(one_kind)["level_min"] is None                                           # 1 kind
    assert all(r["level_src"] is None for r in chapter_rows(rel))


def test_library_s20_a_stated_range_is_never_overridden(root):
    rel = add(root, "stated.pdf", book_pdf("An adventure for characters of 7th to 9th level.", {2: MANY}, chapters=4))
    b = book_row(rel)
    assert (b["level_min"], b["level_max"], b["level_src"]) == (7, 9, "stated")
    assert "adventure's monsters" not in chain.level_note(lk.level_info(rel), 3, 7)


def test_library_s20_monster_ranges_are_clamped_and_narrow():
    assert library.monster_levels(["nothing here"]) is None
    lv = library.monster_levels([MANY * 3])
    assert lv is not None and 1 <= lv[0] <= lv[1] <= 20 and lv[1] - lv[0] + 1 <= library.MONSTER_MAX_SPAN


def test_library_s20_an_older_index_is_estimated_once_with_chapters_untouched(root, monkeypatch):
    rel = add(root, "wolves.pdf", book_pdf("A tale of a mill.", {2: MANY}, chapters=6))
    before = [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in chapter_rows(rel)]
    with library._connect() as conn:          # an index made at chapters version 3, before monsters were used
        conn.execute("UPDATE chapters SET level_min=NULL, level_max=NULL, level_src=NULL")
        conn.execute("UPDATE books SET chapters_ver=3, level_min=NULL, level_max=NULL, level_src=NULL")
    monkeypatch.setattr(library, "_open_pdf", lambda p: (_ for _ in ()).throw(AssertionError("no PDF")))
    library.index_library(root)
    assert [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in chapter_rows(rel)] == before
    assert book_row(rel)["level_src"] == "monsters-low" and book_row(rel)["chapters_ver"] == library.CHAPTERS_VERSION


def blocks(*crs):
    return " ".join(f"Grim thing. Challenge {c} (1,800 XP) Actions: it hits." for c in crs)


def test_library_s20_stat_blocks_give_a_high_level_range_the_bestiary_never_could(root):
    rel = add(root, "deep.pdf", book_pdf("A tale of a mill.", {2: blocks(8, 9, 10, 10, 11, 12)}, chapters=6))
    b = book_row(rel)
    assert b["level_src"] == "monsters" and b["level_min"] >= 8 and b["level_max"] <= 13
    assert b["level_max"] - b["level_min"] <= 3
    assert "adventure's monsters, a range" in chain.level_note(lk.level_info(rel), 2, 9)


def test_library_s20_fractional_challenge_lines_count_and_make_a_low_range():
    lv = library.monster_levels([blocks("1/4", "1/2", "1/8", 1, 2, "1/4")])
    assert lv is not None and lv[2] == "monsters" and lv[0] == 1 and lv[1] <= 4


def test_library_s20_fewer_than_five_stat_blocks_fall_back_to_the_bestiary_only_when_low():
    assert library.monster_levels([blocks(9, 10, 11)]) is None            # too few blocks, no bestiary monsters
    lv = library.monster_levels([blocks(9, 10) + " " + MANY])
    assert lv is not None and lv[2] == "monsters-low" and lv[1] <= library.BESTIARY_MAX_LEVEL
