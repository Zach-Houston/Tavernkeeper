"""An adventure that states no level gets a range estimated from the SRD monsters in its pages.

Small original sample books; no real book is used and nothing talks to Ollama.
"""

from app import adventure_chain as chain, campaign_library as cl, library, library_lookup as lk
from tests.test_library_levels import add, book_pdf, chapter_rows, root  # noqa: F401

BLOCKS = "Grim thing. Challenge {} (1,800 XP) Actions: it hits. "


def blocks(*crs):
    return " ".join(BLOCKS.format(c) for c in crs)


def book_row(rel):
    with library._connect() as conn:
        return dict(conn.execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone())


def test_library_s20_enough_stat_blocks_give_an_estimated_range(root):
    rel = add(root, "blocks.pdf", book_pdf("A tale of a mill.", {2: blocks(2, 3, 3, 4, 5)}, chapters=6))
    b = book_row(rel)
    assert b["level_src"] == "monsters" and (b["level_min"], b["level_max"]) == (3, 6)
    rows = chapter_rows(rel)[1:]
    assert {r["level_src"] for r in rows} == {"estimated"}
    mins = [r["level_min"] for r in rows]
    assert mins == sorted(mins) and mins[0] == b["level_min"]
    info = lk.level_info(rel)
    assert info["level_src"] == "monsters"
    assert "estimated from the adventure's monsters" in chain.level_note(info, 2, 1)
    assert cl._chapter_source(info, 2) == "estimated"
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert st["level_src"] == "monsters" and st["chapters_estimated"] == 6


def test_library_s20_a_chapter_on_the_estimated_book_range_is_marked_estimated():
    info = {"level_min": 5, "level_max": 8, "level_src": "monsters", "chapters": [{"chapter": 1, "level_min": None,
            "level_max": None}]}
    assert cl._chapter_source(info, 1) == "estimated"
    assert "estimated from the adventure's monsters" in chain.level_note(info, 1, 6)
    stated = {**info, "level_src": "stated"}
    assert cl._chapter_source(stated, 1) == "book"
    assert "estimated" not in chain.level_note(stated, 1, 6)


def test_library_s20_a_bestiary_full_of_ordinary_words_gives_no_range(root):
    text = "The guards and the scouts met a wolf, two wolves, a bandit and a commoner. " * 4
    rel = add(root, "words.pdf", book_pdf("A tale of a mill.", {2: text}, chapters=4))
    assert book_row(rel)["level_min"] is None and book_row(rel)["level_src"] is None
    assert library.monster_levels([text]) is None
    assert all(r["level_src"] is None for r in chapter_rows(rel))


def test_library_s20_challenge_lines_match_run_together_and_ocr_text():
    shapes = ["Challenge3 (700XP)", "Challenge 1/4 (50 XP)", "Challenge1/4(50XP)", "Challenge 10 (5,900 XP)",
              "CHALLENGE  2 ( 450 XP)", "Challenge 1 / 2 (100 XP)"]
    for shape in shapes:
        assert len(library._CHALLENGE.findall(shape)) == 1, shape
    for prose in ["a Challenge for the party", "Challenge 3 is hard", "the Challenge rating (CR) of 3",
                  "Challenge (700 XP)", "challenge 3 (about 700 gold)"]:
        assert library._CHALLENGE.search(prose) is None, prose
    lv = library.monster_levels([" ".join(shapes[:5])])
    assert lv is not None and lv[2] == "monsters"


def test_library_s20_the_boundary_is_five_challenge_lines():
    assert library.monster_levels([blocks(4, 4, 4, 4)]) is None
    assert library.monster_levels([blocks(4, 4, 4, 4, 4)]) == (4, 5, "monsters")
    assert library.monster_levels([blocks(4, 4), blocks(4, 4, 4)]) == (4, 5, "monsters")     # across pages
    assert library.monster_levels([blocks(4, 4, 4, 4) + " a guard, a scout, a wolf, a bandit, a cultist"]) is None


def test_library_s20_too_few_stat_blocks_keep_no_range(root):
    rel = add(root, "few.pdf", book_pdf("A tale of a mill.", {2: blocks(9, 10, 11, 12)}, chapters=4))
    assert book_row(rel)["level_min"] is None and book_row(rel)["level_src"] is None
    assert all(r["level_src"] is None for r in chapter_rows(rel))


def test_library_s20_a_stated_range_is_never_overridden(root):
    rel = add(root, "stated.pdf", book_pdf("An adventure for characters of 7th to 9th level.", {2: blocks(1, 1, 1, 1, 1)}, chapters=4))
    b = book_row(rel)
    assert (b["level_min"], b["level_max"], b["level_src"]) == (7, 9, "stated")
    assert "adventure's monsters" not in chain.level_note(lk.level_info(rel), 3, 7)


def test_library_s20_monster_ranges_are_clamped_and_narrow():
    assert library.monster_levels(["nothing here"]) is None
    lv = library.monster_levels([blocks(3, 4, 6, 6, 7, 9)])
    assert lv is not None and 1 <= lv[0] <= lv[1] <= 20 and lv[1] - lv[0] + 1 <= library.MONSTER_MAX_SPAN


def test_library_s20_an_older_index_is_estimated_once_with_chapters_untouched(root, monkeypatch):
    rel = add(root, "blocks.pdf", book_pdf("A tale of a mill.", {2: blocks(2, 3, 3, 4, 5)}, chapters=6))
    before = [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in chapter_rows(rel)]
    with library._connect() as conn:          # an index made at chapters version 4, when the bestiary fallback still existed
        conn.execute("UPDATE chapters SET level_min=NULL, level_max=NULL, level_src=NULL")
        conn.execute("UPDATE books SET chapters_ver=4, level_min=NULL, level_max=NULL, level_src=NULL")
    monkeypatch.setattr(library, "_open_pdf", lambda p: (_ for _ in ()).throw(AssertionError("no PDF")))
    library.index_library(root)
    assert [(r["idx"], r["title"], r["start_page"], r["end_page"]) for r in chapter_rows(rel)] == before
    assert book_row(rel)["level_src"] == "monsters" and book_row(rel)["chapters_ver"] == library.CHAPTERS_VERSION


def test_library_s20_stat_blocks_give_a_high_level_range_the_bestiary_never_could(root):
    rel = add(root, "deep.pdf", book_pdf("A tale of a mill.", {2: blocks(8, 9, 10, 10, 11, 12)}, chapters=6))
    b = book_row(rel)
    assert b["level_src"] == "monsters" and b["level_min"] >= 8 and b["level_max"] <= 13
    assert b["level_max"] - b["level_min"] <= 3
    assert "adventure's monsters, a range" in chain.level_note(lk.level_info(rel), 2, 9)


def test_library_s20_fractional_challenge_lines_count_and_make_a_low_range():
    lv = library.monster_levels([blocks("1/4", "1/2", "1/8", 1, 2, "1/4")])
    assert lv is not None and lv[2] == "monsters" and lv[0] == 1 and lv[1] <= 4

