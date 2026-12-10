"""A text layer made of junk (a font with a custom encoding) is treated like a page with no text layer.

Original synthetic junk and clean text written by this file; no real book is used and nothing talks to Ollama.
"""

import random

import pytest

from app import library
from tests.test_library_index import make_pdf
from tests.test_library_levels import add, book_pdf, root  # noqa: F401

CLEAN = ("The old mill stands at the edge of the village, and the miller says that nobody has ground grain there "
         "since the flood. If the party looks closely they can see boot prints in the mud by the weir, and a lantern "
         "hangs from a hook inside the door. Anyone who listens at the wall hears something move above them.")
STAT_BLOCK = ("Weir Warden Medium construct, unaligned Armor Class 15 (natural armor) Hit Points 45 (6d8 + 18) Speed 30 ft. "
              "STR 16 (+3) DEX 10 (+0) CON 16 (+3) INT 5 (-3) WIS 11 (+0) CHA 3 (-4) Skills Perception +2 Senses "
              "darkvision 60 ft., passive Perception 12 Challenge 2 (450 XP) Actions Slam. Melee Weapon Attack: +5 to hit, "
              "reach 5 ft., one target. Hit: 8 (1d10 + 3) bludgeoning damage.")
TABLE = ("Mill goods Item Cost Weight Flour sack 2 sp 10 lb. Lantern 5 gp 2 lb. Rope, hempen 1 gp 10 lb. Oil flask 1 sp 1 lb. "
         "d6 Result 1 A cart wheel 2 A crow 3 Nothing 4 Mud 5 Mist 6 A bell. DC 10 DC 12 DC 15 STR DEX CON WIS 1d4 2d6 +5 -1")


def junk(seed, alphabet, words=40):
    r = random.Random(seed)
    return " ".join("".join(r.choice(alphabet) for _ in range(r.randint(2, 8))) for _ in range(words))


GARBLED = [
    junk(1, "bcdfghjklmnpqrstvwxzBCDFGHJKLMNPQRSTVWXZ#$%^&*~|{}<>@"),
    junk(2, "abcdefghijklmnopqrstuvwxyz", 60),
    junk(3, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ", 50),
    junk(4, "�\x03\x07ab~", 30),
    junk(5, "АБЖЩ¬¶", 30),
]


GLUED = ["".join(CLEAN.split()), "".join(STAT_BLOCK.split()) + "".join(CLEAN.split()),
         "Thepartywalksontothebridgeandthemillerwaitsbytheweirwithalanternandalongcoldstory" * 3]


PARTLY_GLUED = (CLEAN + " " + "Thepartywalksontothebridgeandthemillerwaitsbytheweir" * 3 + " " + CLEAN + " "
                + "Alanternhangsfromahookinsidethedoorandthewindmovesoverthehills" * 2)
LONG_WORDS = ("It is counterproductive to argue, and characteristically the miller does, about the weir. " + CLEAN + " "
              + CLEAN + " " + STAT_BLOCK)


def run_share(text):
    import re
    letters = re.findall(r"[^\W\d_]+", text)
    return sum(len(r) for r in letters if len(r) >= library.GARBLE_RUN_LENGTH) / sum(len(r) for r in letters)


def test_library_garbled_glued_words_count_at_a_modest_share_but_long_words_do_not():
    assert 0.2 <= run_share(PARTLY_GLUED) <= 0.4 and library.is_garbled(PARTLY_GLUED)
    assert run_share(LONG_WORDS) < 0.2 and not library.is_garbled(LONG_WORDS)


@pytest.mark.parametrize("text", GARBLED + GLUED)
def test_library_garbled_junk_text_layers_are_flagged(text):
    assert library.is_garbled(text)


@pytest.mark.parametrize("text", [CLEAN, STAT_BLOCK, TABLE, CLEAN + " " + STAT_BLOCK, "Short page.", "", "\n\n  \n", "A",
                                  "Antidisestablishmentarianism is one long word on an otherwise clean page. " + CLEAN,
                                  "Café naïve façade — “quoted” • bullet " * 5 + CLEAN,
                                  "ﬁnd the ﬂour in the mill and the weir " * 4])
def test_library_garbled_clean_pages_tables_and_stat_blocks_are_not_flagged(text):
    assert not library.is_garbled(text)


def info_of(rel):
    with library._connect() as conn:
        return dict(conn.execute("SELECT * FROM books WHERE rel_path=?", (rel,)).fetchone())


def junk_book(root, name, garbled_pages):
    pages = [[CLEAN]] + [[junk(10 + n, "bcdfghjklmnpqrstvwxz#$%^&*~|{}")] if n in garbled_pages else [CLEAN + f" Page {n}."]
                         for n in range(1, 8)]
    return add(root, name, make_pdf(pages))


def stored(rel):
    b = info_of(rel)
    with library._connect() as conn:
        return b, [t for _p, t in library._page_texts(conn, b["id"], 1, b["pages"])]


def test_library_garbled_without_ocr_the_junk_pages_are_blank_and_counted(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    rel = junk_book(root, "few.pdf", {3})
    b, txt = stored(rel)
    assert b["status"] == "indexed" and b["garbled_pages"] == 1
    assert not any(library.is_garbled(t) for t in txt) and sum(1 for t in txt if not t) == 1
    st = [x for x in library.status()["books"] if x["path"] == rel][0]
    assert st["garbled_pages"] == 1


def test_library_garbled_a_mostly_junk_book_is_reported_like_an_unreadable_one(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    rel = junk_book(root, "most.pdf", {1, 2, 3, 4, 5})
    b = info_of(rel)
    assert b["status"] == "unreadable" and "Garbled text" in b["reason"] and "OCR" in b["reason"]
    assert b["garbled_pages"] == 5


def test_library_garbled_pages_are_read_by_ocr_when_it_is_available(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: True)
    monkeypatch.setattr(library, "_ocr_page", lambda doc, i: "The miller waits by the weir. " * 6)
    rel = junk_book(root, "ocr.pdf", {2, 3, 4, 5, 6})
    b, txt = stored(rel)
    assert b["status"] == "indexed" and b["garbled_pages"] == 5 and b["ocr_pages"] == 5
    assert all(txt) and not any(library.is_garbled(t) for t in txt)


def test_library_garbled_an_already_indexed_book_is_rechecked_once_from_its_stored_pages(root, monkeypatch):
    monkeypatch.setattr(library, "ocr_available", lambda: False)
    rel = add(root, "old.pdf", book_pdf("A tale of a mill.", chapters=6))
    b = info_of(rel)
    with library._connect() as conn:         # an index made before the check: junk stored on page 4, version unset
        conn.execute("DELETE FROM pages_fts WHERE rowid=?", (library._rowid(b["id"], 4),))
        conn.execute("INSERT INTO pages_fts (rowid, text) VALUES (?, ?)", (library._rowid(b["id"], 4), GARBLED[0]))
        conn.execute("UPDATE books SET garble_ver=0, garbled_pages=0 WHERE id=?", (b["id"],))
    library.index_library(root)
    b, txt = stored(rel)
    assert b["garble_ver"] == library.GARBLE_VERSION and b["garbled_pages"] == 1 and b["status"] == "indexed"
    assert txt[3] == GARBLED[0] and b["garbled_left"] == 1      # kept as stored (no OCR): counted, never blanked
    library.index_library(root)              # once only
    assert info_of(rel)["garbled_pages"] == 1


def test_library_garbled_a_clean_indexed_book_is_stamped_without_reading_the_pdf(root, monkeypatch):
    rel = add(root, "clean.pdf", book_pdf("A tale of a mill.", chapters=6))
    with library._connect() as conn:
        conn.execute("UPDATE books SET garble_ver=0")
    monkeypatch.setattr(library, "_open_pdf", lambda p: pytest.fail("the PDF was opened"))
    library.index_library(root)
    assert info_of(rel)["garble_ver"] == library.GARBLE_VERSION
