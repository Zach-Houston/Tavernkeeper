"""Library lookup: the passages the DM gets for the current chapter, area and NPCs.

All books are tiny original PDFs written by the tests; no real book is ever used.
"""

import pytest

from app import db, library, library_lookup as lk
from tests.test_library_index import make_pdf

FILLER = "The wind moved over the hills and the road wound on past the fields and the stone walls. "


def filler(n_words: int) -> str:
    out = (FILLER * (n_words // 17 + 1)).split()[:n_words]
    return " ".join(out)


def para(*sentences: str) -> list[str]:
    """Page lines: the given sentences, then a little filler, wrapped into short lines."""
    words = (" ".join(sentences) + " " + filler(60)).split()
    return [" ".join(words[i:i + 12]) for i in range(0, len(words), 12)]


def adventure() -> bytes:
    pages = [
        para("The Mill at Dusk. An adventure for characters of 3rd to 5th level."),                 # 1
        para("Chapter One starts in the village of Ashford. Bryn Tolliver keeps the inn."),          # 2
        para("M1. The old mill stands by the river. Wheel and sluice gates. Miller Oswin waits here."),  # 3
        para("Chapter Two: Under the Mill. Suitable for 4th-level characters."),                      # 4
        para("M3. The flooded cellar. Cold water covers the floor and a sunken chest holds an iron key."),  # 5
        para("Captain Veyra Dunmoor commands the smugglers here and fights with a rapier."),         # 6
        para("A creature that is grappled has speed 0. Use the grappled condition for the rope trap."),  # 7
        para("Chapter Three: The Road Home. The tolls of the old mill road are collected by Bryn Tolliver."),  # 8
        para("M3 is mentioned again in the epilogue, where the cellar is drained."),                   # 9
    ]
    return make_pdf(pages, [("Chapter One: Ashford", 0), ("Chapter Two: Under the Mill", 3),
                            ("Chapter Three: The Road Home", 7)])


def setting() -> bytes:
    return make_pdf([
        para("Brindlemarch is a market town on the western coast known for its salt works."),
        para("The hills of Karrowdeep hide old barrows. Nothing else is said of the coast."),
        para("Brindlemarch has a harbour, a guild of net makers and a famous cheese fair."),
    ])


@pytest.fixture
def lib(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    (root / "settings").mkdir()
    (root / "campaigns" / "mill_adventure.pdf").write_bytes(adventure())
    (root / "settings" / "coast_setting.pdf").write_bytes(setting())
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    return root


BOOK = "campaigns/mill_adventure.pdf"


def test_library_lookup_outline_is_titles_and_pages_without_text(lib):
    out = lk.chapter_outline(BOOK)
    assert [(c["chapter"], c["start_page"], c["end_page"]) for c in out] == [(1, 1, 3), (2, 4, 7), (3, 8, 9)]
    assert out[1]["title"].startswith("Chapter Two")
    assert all(set(c) == {"chapter", "title", "start_page", "end_page", "matter"} for c in out)
    assert [c["matter"] for c in out] == [None, None, None]
    assert lk.chapter_outline("campaigns/missing.pdf") == []


def test_library_lookup_level_info_per_book_and_chapter(lib):
    info = lk.level_info(BOOK)
    assert (info["level_min"], info["level_max"]) == (3, 5)
    assert [(c["level_min"], c["level_max"]) for c in info["chapters"]] == [(3, 5), (4, 4), (5, 5)]   # no level of its own: estimated
    assert lk.level_info("nothing") is None


def test_library_lookup_area_key_finds_the_area_in_the_current_chapter_first(lib):
    out = lk.find_passages(BOOK, ["M3"], chapter=2)
    assert out and out[0]["page"] == 5 and out[0]["scope"] == "chapter" and out[0]["chapter"] == 2
    assert "flooded cellar" in out[0]["text"]
    # the epilogue also mentions M3: it follows, from the rest of the book
    assert [(r["page"], r["scope"]) for r in out] == [(5, "chapter"), (9, "book")]


def test_library_lookup_area_name_matches_a_phrase_and_its_words(lib):
    out = lk.find_passages(BOOK, "the old mill", chapter="Chapter One")
    assert out[0]["scope"] == "chapter" and out[0]["page"] == 3
    assert any(r["page"] == 8 for r in out)          # book-wide: the toll road passage


def test_library_lookup_chapter_scope_beats_a_better_match_elsewhere(lib):
    chap1 = lk.find_passages(BOOK, ["Bryn Tolliver"], chapter=1, max_passages=1)
    chap3 = lk.find_passages(BOOK, ["Bryn Tolliver"], chapter=3, max_passages=1)
    assert [r["page"] for r in chap1] == [2] and [r["page"] for r in chap3] == [8]


def test_library_lookup_npc_names(lib):
    out = lk.find_passages(BOOK, ["Captain Veyra Dunmoor", "Miller Oswin"], chapter=2)
    pages = {r["page"] for r in out}
    assert pages == {3, 6} and next(r for r in out if r["page"] == 6)["scope"] == "chapter"


def test_library_lookup_rule_term(lib):
    out = lk.find_passages(BOOK, ["grappled"], chapter=2)
    assert out and out[0]["page"] == 7 and "speed 0" in out[0]["text"]


def test_library_lookup_unknown_terms_and_bad_input_give_nothing(lib):
    assert lk.find_passages(BOOK, ["Zzyzx"]) == []
    assert lk.find_passages(BOOK, []) == []
    assert lk.find_passages(BOOK, ['"', "(", "NEAR(", "*"]) == []      # FTS syntax characters are harmless
    assert lk.find_passages("campaigns/missing.pdf", ["mill"]) == []


def test_library_lookup_budget_is_respected(lib):
    out = lk.find_passages(BOOK, ["mill", "cellar", "road", "wind", "hills"], max_passages=50,
                           max_words=10_000, max_tokens=100_000)
    assert 1 <= len(out) <= lk.MAX_PASSAGES
    assert all(len(r["text"].split()) <= lk.MAX_WORDS + 2 for r in out)
    assert sum(lk._tokens(r["text"]) for r in out) <= lk.MAX_TOKENS
    tight = lk.find_passages(BOOK, ["mill", "cellar", "road", "wind", "hills"], max_words=60, max_tokens=120)
    assert sum(lk._tokens(r["text"]) for r in tight) <= 120
    assert all(len(r["text"].split()) <= 62 for r in tight)
    one = lk.find_passages(BOOK, ["wind"], max_passages=1)
    assert len(one) == 1


def test_library_lookup_never_dumps_a_whole_book(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "campaigns").mkdir(parents=True)
    long_pages = [para(f"Page {i + 1} mentions the lantern keeper. " + filler(400)) for i in range(30)]
    (root / "campaigns" / "long_book.pdf").write_bytes(make_pdf(long_pages))
    db.update_settings({"library_path": str(root)})
    library.index_library(root)
    out = lk.find_passages("campaigns/long_book.pdf", ["lantern keeper"], max_passages=50, max_words=5000,
                           max_tokens=10**6)
    total_words = sum(len(r["text"].split()) for r in out)
    assert len(out) <= lk.MAX_PASSAGES and total_words <= lk.MAX_PASSAGES * lk.MAX_WORDS + 2 * lk.MAX_PASSAGES
    assert total_words < 0.2 * 30 * 400                 # a small fraction of the book


def test_library_lookup_setting_book_by_place_name(lib):
    out = lk.find_setting_place("Brindlemarch")
    assert out and all(r["book"] for r in out)
    assert {r["page"] for r in out} == {1, 3}
    assert lk.find_setting_place("Zzyzx") == []
    # adventures are not searched by a setting lookup
    assert all("mill_adventure" not in r["book"].lower() for r in out)


def test_library_lookup_books_listing_has_no_text(lib):
    listing = lk.books()
    assert {b["kind"] for b in listing} == {"adventure", "setting"}
    assert all("text" not in b for b in listing) and len(lk.books("setting")) == 1


# --- the privacy guard --------------------------------------------------------------------------

@pytest.mark.parametrize("url", ["http://localhost:11434", "http://127.0.0.1:11434", "http://[::1]:11434",
                                 "http://127.1.2.3:11434", "localhost:11434", "http://LOCALHOST"])
def test_library_guard_allows_loopback_urls(url):
    assert lk.library_allowed({"ollama_url": url})
    assert lk.library_allowed({"ollama_url": url}).reason == ""


@pytest.mark.parametrize("url", ["http://192.168.1.20:11434", "http://10.0.0.5:11434", "http://gpu-box:11434",
                                 "https://ollama.example.com", "http://203.0.113.9:11434", "http://0.0.0.0:11434",
                                 "http://localhost.evil.example:11434", "", "not a url at all", "http://[::2]:1"])
def test_library_guard_refuses_other_hosts_with_a_reason(url):
    a = lk.library_allowed({"ollama_url": url})
    assert not a and a.ok is False and "isn't on this computer" in a.reason


def test_library_guard_uses_the_saved_setting_and_turns_lookups_off(lib):
    assert lk.library_allowed()                         # the default is localhost
    assert lk.find_passages(BOOK, ["M3"])
    db.update_settings({"ollama_url": "http://192.168.1.20:11434"})
    assert not lk.library_allowed()
    assert lk.find_passages(BOOK, ["M3"]) == [] and lk.find_setting_place("Brindlemarch") == []
    status = library.status()
    assert status["lookup"]["allowed"] is False and "isn't on this computer" in status["lookup"]["reason"]
    db.update_settings({"ollama_url": "http://localhost:11434"})
    assert library.status()["lookup"] == {"allowed": True, "reason": ""}


def test_library_status_api_never_carries_book_text(lib):
    status = library.status()
    blob = repr(status)
    for text in ("flooded cellar", "Veyra", "Brindlemarch", "iron key"):
        assert text not in blob


def test_library_lookup_numeric_chapter_string_means_the_chapter_number():
    chapters = [{"idx": 1, "title": "Chapter 3 recap"}, {"idx": 2, "title": "The Harbour"}, {"idx": 3, "title": "The Light"}]
    assert lk._chapter(chapters, "3")["title"] == "The Light"
    assert lk._chapter(chapters, " 2 ")["idx"] == 2
    assert lk._chapter(chapters, 3)["idx"] == 3 and lk._chapter(chapters, "9") is None
    assert lk._chapter(chapters, "harbour")["idx"] == 2


def test_library_fit_is_a_hard_bound_even_for_very_long_tokens():
    text = " ".join(["x" * 300] * 40)
    assert lk._tokens(lk._fit(text, 60)) <= 60
    assert lk._tokens(lk._fit("short words here", 60)) <= 60
