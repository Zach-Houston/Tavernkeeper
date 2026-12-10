"""Round 8: where a hero enters an adventure, rules text is not an adventure's level, and the chapter-level notes.

Small original sample books written by this file; no real book is used and nothing talks to Ollama.
"""

import pytest

from app import adventure_chain as chain, library, library_lookup as lk
from tests.test_library_levels import add, book_pdf, root  # noqa: F401


# --- entering at a later chapter only when it is needed -------------------------------------------------------

def test_library_r8_a_hero_inside_a_small_book_starts_at_its_first_chapter(root):
    rel = add(root, "small.pdf", book_pdf("An adventure for characters of 1st to 3rd level.", chapters=6))
    entry = chain.entry_chapter(rel, 2)
    assert entry is not None and entry["first"] and entry["chapter"] == 2


def test_library_r8_a_hero_far_above_the_first_chapter_enters_where_the_range_holds_them(root):
    rel = add(root, "wide.pdf", book_pdf("An adventure for characters of 1st to 10th level.", chapters=8))
    entry = chain.entry_chapter(rel, 7)
    assert entry is not None and not entry["first"]
    assert entry["lo"] <= 7 <= entry["hi"]
    start = chain.entry_chapter(rel, 1)
    assert start is not None and start["first"]


def test_library_r8_a_stated_chapter_is_the_entry_for_its_level(root):
    rel = add(root, "pinned.pdf", book_pdf("An adventure for characters of 1st to 10th level.",
                                           {4: "Suitable for 5th-level characters."}, chapters=8))
    info = lk.level_info(rel)
    first = [c for c in info["chapters"] if c["chapter"] == 2][0]
    assert first["level_max"] < 5                              # the first chapter's range tops out below 5
    entry = chain.entry_chapter(rel, 5)
    assert entry is not None and entry["chapter_title"].endswith("The Place 4") and entry["lo"] == 5


def test_library_r8_a_hero_above_the_whole_book_keeps_the_old_answer(root):
    rel = add(root, "wide.pdf", book_pdf("An adventure for characters of 1st to 10th level.", chapters=8))
    assert chain.entry_chapter(rel, 15) is None


def test_library_r8_an_estimated_chapter_with_a_wider_range_says_so(root):
    rel = add(root, "wide.pdf", book_pdf("An adventure for characters of 1st to 10th level.", chapters=4))
    info = lk.level_info(rel)
    chapter = next(c for c in info["chapters"] if c["level_src"] == "estimated" and c["level_max"] > c["level_min"])
    note = chain.level_note(info, chapter["chapter"], chapter["level_min"])
    assert f"written for levels {chapter['level_min']}-{chapter['level_max']} (estimated from the adventure's range" in note


# --- rules text and layout words are not hero levels --------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Level 3 characters have 24 hit points.",
    "Characters that are level 3 must save.",
    "Level 7 characters should avoid it.",
    "Levels 3-4 of the dungeon are flooded.",
    "The characters level 2 and 3 spell slots are listed.",
    "Page 3-5 levels of detail are shown.",
])
def test_library_r8_rules_and_layout_text_sets_no_range(text):
    assert library.find_levels(text) is None
    assert library.find_levels(text, strict=True) is None


@pytest.mark.parametrize("text,expected", [
    ("An adventure for four 3rd-level characters.", (3, 3)),
    ("A quest designed for characters of level 3.", (3, 3)),
    ("To play this, the characters should be 5th level to begin.", (5, 5)),
    ("Suitable for a party with APL 4.", (4, 4)),
    ("This adventure is for characters that are level 3 or so.", (3, 3)),
    ("Levels 3-4 of the tale.", (3, 4)),
])
def test_library_r8_adventure_phrasings_still_set_the_level(text, expected):
    assert library.find_levels(text) == expected


def test_library_r8_a_range_phrase_beats_a_stray_single_level_sentence():
    both = "Level 6 characters can try it. An adventure for levels 1-4. Designed for 3rd-level characters."
    assert library.find_levels(both) == (1, 4)
    assert library.find_levels("Designed for 3rd-level characters. For levels 1-4.") == (1, 4)
    assert library.find_levels("Designed for 3rd-level characters.") == (3, 3)
