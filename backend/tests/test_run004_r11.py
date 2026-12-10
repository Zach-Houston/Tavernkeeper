"""Round-11 review fixes: name swaps, garbled re-check that never destroys text, outline range restore, hero checks.

Original synthetic text only; no real book and nothing talks to Ollama.
"""

import pytest

from app import content, library, library_outlines as lo
from tests.test_library_levels import add, book_pdf, root  # noqa: F401
from tests.test_library_s22_garbled import CLEAN, GARBLED, info_of, junk_book, stored
from tests.test_library_s22_outlines import entry, indexed, sample_chapters, write


# --- 2: _swap_name -----------------------------------------------------------------------------------------

def test_swap_name_never_rescans_the_new_name():
    assert content._swap_name("Rowan Hale met Rowan.", "Rowan Hale", "Rowan the Bold") == "Rowan the Bold met Rowan the Bold."
    assert content._swap_name("Rowan Hale and Rowan.", "Rowan Hale", "Mira Rowan") == "Mira Rowan and Mira."
    assert content._swap_name("Rowan Hale, Rowan's pack, Rowanna.", "Rowan Hale", "Mira Ash") == "Mira Ash, Mira's pack, Rowanna."


def test_swap_name_leaves_honorifics_alone():
    text = "Sir Roland rode with Sir Aldric and Lady Vane."
    assert content._swap_name(text, "Sir Roland", "Mira Ash") == "Mira Ash rode with Sir Aldric and Lady Vane."


# --- 3/4: odd characters ----------------------------------------------------------------------------------

NON_ENGLISH = [
    "Старый мельник стоит у реки, и никто не слышал, чтобы колесо вертелось с тех пор, как случился паводок. " * 3,
    "Η παλιά μυλωνού στέκεται στην άκρη του χωριού και κανείς δεν έχει αλέσει σιτάρι εδώ από την πλημμύρα. " * 3,
    "古い水車小屋は村のはずれに立っていて、洪水以来誰もそこで穀物を挽いていないと粉屋は言う。" * 4,
    "Ngôi nhà máy cũ đứng ở rìa làng và người thợ xay nói rằng không ai xay lúa ở đó kể từ trận lụt. " * 3,
    "El viejo molino está al borde del pueblo, y el molinero dice que nadie ha molido grano allí desde la riada. " * 3,
]
HANDOUT = ("☐ Torch ☐ Rope ☐ Rations ☐ Waterskin ☑ Map ▪ Door ▪ Key ───── "
           "│ Room 1 │ Room 2 │ ┌──┐ └──┘ ☐ Lantern ☐ Oil ") * 3


@pytest.mark.parametrize("text", NON_ENGLISH + [HANDOUT, HANDOUT + CLEAN])
def test_other_scripts_and_handout_glyphs_are_not_garbled(text):
    assert not library.is_garbled(text)


def test_broken_encoding_characters_are_still_garbled():
    assert library.is_garbled(("ab  cd �\x03 ") * 12)


# --- 3: re-check never destroys text ---------------------------------------------------------------------

def put_junk(rel, page=4):
    b = info_of(rel)
    with library._connect() as conn:
        conn.execute("DELETE FROM pages_fts WHERE rowid=?", (library._rowid(b["id"], page),))
        conn.execute("INSERT INTO pages_fts (rowid, text) VALUES (?, ?)", (library._rowid(b["id"], page), GARBLED[0]))
        conn.execute("UPDATE books SET garble_ver=0, garbled_pages=0, garbled_left=0 WHERE id=?", (b["id"],))
    return b


def test_recheck_without_ocr_keeps_the_text_and_reports_it(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    rel = add(root, "old.pdf", book_pdf("A tale of a mill.", chapters=6))
    blank_before = info_of(rel)["blank_pages"]
    put_junk(rel)
    library.index_library(root)
    b, txt = stored(rel)
    assert b["status"] == "indexed" and txt[3] == GARBLED[0] and b["garbled_left"] == 1 and b["blank_pages"] == blank_before
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert st["garbled_left"] == 1


def test_recheck_never_marks_a_book_unreadable_even_when_every_page_is_junk(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    rel = add(root, "old.pdf", book_pdf("A tale of a mill.", chapters=6))
    b = info_of(rel)
    with library._connect() as conn:
        for p in range(1, b["pages"] + 1):
            conn.execute("DELETE FROM pages_fts WHERE rowid=?", (library._rowid(b["id"], p),))
            conn.execute("INSERT INTO pages_fts (rowid, text) VALUES (?, ?)", (library._rowid(b["id"], p), GARBLED[0]))
        conn.execute("UPDATE books SET garble_ver=0")
    library.index_library(root)
    b, txt = stored(rel)
    assert b["status"] == "indexed" and all(t == GARBLED[0] for t in txt) and b["garbled_left"] == b["pages"]


def test_recheck_replaces_a_page_only_with_better_ocr_text(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: GARBLED[1])           # OCR is junk too
    rel = add(root, "old.pdf", book_pdf("A tale of a mill.", chapters=6))
    put_junk(rel)
    library.index_library(root)
    b, txt = stored(rel)
    assert txt[3] == GARBLED[0] and b["garbled_left"] == 1 and b["ocr_pages"] == 0
    put_junk(rel)
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: "The miller waits by the weir. " * 6)
    library.index_library(root)
    b, txt = stored(rel)
    assert txt[3].startswith("The miller") and b["garbled_left"] == 0 and b["ocr_pages"] == 1 and b["status"] == "indexed"


# --- 5: the 30% rule counts across runs ---------------------------------------------------------------------

def test_garbled_pages_count_across_stopped_runs(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    monkeypatch.setattr(library, "BATCH_PAGES", 2)
    rel = junk_book(root, "most.pdf", {1, 2, 3, 4, 5})         # add() indexes it whole: unreadable
    assert info_of(rel)["status"] == "unreadable"
    calls = {"n": 0}

    def stop_after_first_batch():
        calls["n"] += 1
        return calls["n"] >= 3
    library.index_library(root, reindex=True, only=rel, stop=stop_after_first_batch)
    b = info_of(rel)
    assert b["status"] != "unreadable" and 0 < b["pages_done"] < b["pages"]
    first = b["garbled_left"]
    assert first >= 1
    library.index_library(root)
    b = info_of(rel)
    assert b["garbled_left"] > first and b["status"] == "unreadable" and "Garbled text" in b["reason"]


# --- 6: outline ranges --------------------------------------------------------------------------------------

def test_outline_without_a_range_restores_the_apps_own_range(root):
    rel, size, pages = indexed(root)
    with library._connect() as conn:
        conn.execute("UPDATE books SET level_min=2, level_max=4, level_src='stated' WHERE rel_path=?", (rel,))
    write([entry(rel, size, pages, sample_chapters(), level_min=3, level_max=5)])
    b = info_of(rel)
    assert (b["level_min"], b["level_max"], b["level_src"]) == (3, 5, "outline")
    write([entry(rel, size, pages, sample_chapters())], bump=3)               # the range was removed from the entry
    b = info_of(rel)
    assert (b["level_min"], b["level_max"], b["level_src"]) == (2, 4, "stated") and b["outline"] == 1


def test_outline_without_a_range_clears_one_the_book_never_had(root):
    rel, size, pages = indexed(root)
    with library._connect() as conn:
        conn.execute("UPDATE books SET level_min=NULL, level_max=NULL, level_src=NULL WHERE rel_path=?", (rel,))
    write([entry(rel, size, pages, sample_chapters(), level_min=3, level_max=5)])
    write([entry(rel, size, pages, sample_chapters())], bump=3)
    b = info_of(rel)
    assert (b["level_min"], b["level_max"], b["level_src"]) == (None, None, None)


def test_unapply_with_no_saved_parse_clears_the_levels(root):
    rel, size, pages = indexed(root)
    write([entry(rel, size, pages, sample_chapters(), level_min=3, level_max=5)])
    bid = info_of(rel)["id"]
    with library._connect() as conn:
        conn.execute("DELETE FROM own_parse WHERE book_id=?", (bid,))
        lo._unapply(conn, bid)
        r = conn.execute("SELECT level_min, level_max, level_src FROM books WHERE id=?", (bid,)).fetchone()
    assert tuple(r) == (None, None, None)


# --- the glued-number guard on the heading regexes ----------------------------------------------------------

@pytest.mark.parametrize("line", ["Bookone of tales", "Sceneten", "Partone"])
def test_title_regexes_refuse_glued_lowercase_number_words(line):
    assert library._KEYWORD_TITLE.match(line) is None and library._PART_TITLE.match(line) is None


@pytest.mark.parametrize("line", ["Chapter One", "ChapterOne", "Part I", "PartII", "Chapter1", "Scene 4", "Book three"])
def test_title_regexes_still_accept_real_headings(line):
    assert library._KEYWORD_TITLE.match(line) is not None


# --- 8: a posted hero is validated like the wizard's ---------------------------------------------------------

def good_hero():
    return content.Character.model_validate(content.load_template("briarhollow")["character"]).model_dump(by_alias=True)


def test_parse_hero_accepts_a_template_hero_and_refuses_odd_sheets():
    assert content.parse_hero(good_hero()).name
    six = {"strength": 10, "dexterity": 10, "constitution": 10, "intelligence": 10, "wisdom": 10, "charisma": 10}
    for change in ({"abilities": {**six, "strength": 40}}, {"abilities": {**six, "strength": 0}},
                   {"abilities": {"strength": 10}}, {"max_hp": 0}, {"hp": 0}, {"level": 21}, {"race": "Space Whale"},
                   {"class": "Pilot"}, {"name": "x" * 200}):
        with pytest.raises(ValueError):
            content.parse_hero({**good_hero(), **change})


def test_parse_hero_accepts_a_guidebook_race_the_sheet_records():
    h = {**good_hero(), "race": "Skyborn", "library_options": [{"kind": "race", "name": "Skyborn"}]}
    assert content.parse_hero(h).race == "Skyborn"


# --- capital consonant-only pseudo-words ----------------------------------------------------------------------

def _caps_junk(n=45):
    import random
    r = random.Random(7)
    return " ".join("".join(r.choice("PMFKDGHTRSBLNWZCQVX") for _ in range(r.randint(3, 6))) for _ in range(n))


NOTATION = ("The Weir Warden uses STR DEX CON checks, 12 HP and 50 XP at CR 2 (PHB p. 12). It deals 1d6 and 2d8 damage, "
            "DC 15 save, AC 14, STR 16 DEX 10 CON 16 INT 5 WIS 11 CHA 3. ") + CLEAN


def test_consonant_only_capital_pseudo_words_are_garbled():
    assert library.is_garbled(_caps_junk())
    assert library.is_garbled("The party enters. " + _caps_junk(40))        # most of the words are junk


def test_abbreviations_and_dice_notation_do_not_trip_the_no_vowel_test():
    assert not library.is_garbled(NOTATION)
    assert not library.is_garbled(NOTATION + " " + NOTATION)
    assert not library.is_garbled(_caps_junk(20))                          # under the 30-word floor: too little to judge
