"""Guidebook option extraction on the shapes real guidebooks have: no outline at all, a deep outline with a
"character options" chapter holding the races and feats, headings split over two lines, ALL CAPS or letter-spaced
headings, noisy (scanned-style) lines, and the false positives to avoid; plus the excerpt rule (an option's
excerpt is its own text, never a neighbour's heading) and the once-only rebuild of options by version.
The guidebooks are tiny original PDFs written here (invented options); no real book is used."""

import pytest

from app import db, guidebook, library
from tests.test_library_options import make_pdf


@pytest.fixture
def shelf(tmp_path):
    db.init(tmp_path / "app.sqlite3")
    root = tmp_path / "books"
    (root / "guidebooks").mkdir(parents=True)
    db.update_settings({"library_path": str(root)})
    guidebook.reset_busy()

    def add(stem: str, pdf: bytes) -> None:
        (root / "guidebooks" / f"{stem}.pdf").write_bytes(pdf)

    add.root = root
    yield add
    library.reset_index()
    db.update_settings({"library_path": ""})


def index(shelf) -> None:
    library.index_library(shelf.root)


def rows(stem: str) -> list:
    with library._connect() as conn:
        return conn.execute("SELECT o.* FROM options o JOIN books b ON b.id = o.book_id WHERE b.title LIKE ? "
                            "ORDER BY o.kind, o.page, o.id", (f"%{stem}%",)).fetchall()


def names(stem: str, kind: str) -> list[str]:
    return [r["name"] for r in rows(stem) if r["kind"] == kind]


def no_outline_book() -> bytes:
    return make_pdf([
        ["Almanac of the Fens", "Brightfen",
         "Reed towns beside slow water.",
         "Creature Type. Humanoid", "Size. Medium", "Speed. 30 feet.", "Languages. Common and Reedspeech.",
         "Marrowkin of the", "Deep Hollows",
         "Cave dwellers who keep to the dark.",
         "Size. Small", "Speed. 25 feet.", "Darkvision. 60 feet.", "Languages. Common."],
        ["Almanac of the Fens", "STONEWAKE",
         "Hill folk with a long memory for debts.",
         "Creature Type. Humanoid", "Size. Medium", "Speed. 30 feet.", "Languages. Common.",
         "Boats", "Reed Boat", "Net Raft", "Stone Barge", "12 gp",
         "Feats are optional and the table decides whether to use them."],
        ["Almanac of the Fens", "Lamp Keeper", "Prerequisite: Wisdom 13 or higher",
         "You tend flames well and keep them lit in the strongest wind.",
         "Net Weaver", "Prerequisite: Proficiency with nets",
         "You mend and throw a net with great skill.",
         "Whisper Step", "Prerequisite: 5th level, Pact of the Chain",
         "A warlock option and not a feat.",
         "Shore Drill", "Prerequisite: 3rd level", "A class option gated only by level."],
        ["Almanac of the Fens", "Barbarian", "Path of the Reed Wolf", "Barbarians who hunt in packs along the shore.",
         "Path of the Salt Bear", "Barbarians who stand alone against the surf and the storm.",
         "Cleric", "Tide Domain", "Clerics who read the turning of the water for their people."],
    ])


def test_library_options_without_an_outline_found_by_trait_blocks_prerequisites_and_names(shelf):
    shelf("fenbook", no_outline_book())
    index(shelf)
    races = names("fenbook", "race")
    assert races == ["Brightfen", "Marrowkin of the Deep Hollows", "Stonewake"]      # split and ALL CAPS headings
    assert names("fenbook", "feat") == ["Lamp Keeper", "Net Weaver"]               # not the invocation, not level-only
    subs = {r["name"]: r["class_name"] for r in rows("fenbook") if r["kind"] == "subclass"}
    assert subs == {"Path of the Reed Wolf": "barbarian", "Path of the Salt Bear": "barbarian",
                    "Tide Domain": "cleric"}   # a Domain is a cleric's
    everything = " ".join(r["name"] for r in rows("fenbook"))
    for junk in ("Almanac", "Boats", "Reed Boat", "Net Raft", "Whisper Step", "Shore Drill", "Feats are"):
        assert junk not in everything


def test_library_options_excerpts_stop_at_the_next_option(shelf):
    shelf("fenbook", no_outline_book())
    index(shelf)
    by = {r["name"]: r["excerpt"] for r in rows("fenbook")}
    assert by["Brightfen"].startswith("Reed towns") and "Marrowkin" not in by["Brightfen"]
    assert "Deep Hollows" not in by["Brightfen"]
    assert "Stonewake" not in by["Marrowkin of the Deep Hollows"] and "Stonewake".upper() not in by["Marrowkin of the Deep Hollows"]
    assert "Net Weaver" not in by["Lamp Keeper"] and by["Lamp Keeper"].startswith("You tend flames")
    assert "Tide Domain" not in by["Path of the Reed Wolf"] and by["Path of the Reed Wolf"].startswith("Barbarians who hunt")
    assert "Almanac" not in " ".join(by.values())                                    # a running head is not text


def deep_outline_book() -> bytes:
    pages = [["Character Options", "Choose a people, a calling and a knack."],
             ["Peoples of the Coast"],
             ["Ashkin", "Ember-touched wanderers.", "Size. Medium", "Speed. 30 feet.", "Languages. Common.",
              "Gullwing", "Light-boned sky watchers.", "Size. Small", "Speed. 25 feet.", "Languages. Common."],
             ["Knacks", "Sky Reader", "Prerequisite: Wisdom 13 or higher", "You read weather in feathers."],
             ["Appendix A", "Tables of weather."]]
    outline = [(0, "Character Options", 0), (1, "Peoples of the Coast", 1), (2, "Core Peoples", 1),
               (3, "Ashkin", 2), (3, "Gullwing", 2), (1, "Knacks", 3), (0, "Appendix A", 4)]
    return make_pdf(pages, outline)


def test_library_options_races_below_a_grouping_level_and_in_a_character_options_chapter(shelf):
    shelf("coastbook", deep_outline_book())
    index(shelf)
    assert names("coastbook", "race") == ["Ashkin", "Gullwing"]
    assert names("coastbook", "feat") == ["Sky Reader"]
    by = {r["name"]: r["excerpt"] for r in rows("coastbook")}
    assert "Gullwing" not in by["Ashkin"] and by["Ashkin"].startswith("Ember-touched")
    assert "Appendix" not in by["Sky Reader"] and by["Sky Reader"].startswith("You read weather")


def test_library_options_outline_entries_on_one_page_do_not_share_text(shelf):
    pages = [["Druid", "Druid Circles", "Circle of Tides", "Druids of the tide who heal the shore.",
              "Circle of Embers", "Druids of the ember who guard the old forest."],
             ["Spells", "Tide Pull", "Evocation cantrip", "A tug of water that moves a small object.",
              "Ember Ward", "1st-level abjuration", "A shield of warm light that lasts for an hour and "
              "more words so that the entry runs well past thirty words in all, which must not be cut short.",
              "Appendix B", "Notes."]]
    outline = [(0, "Druid", 0), (1, "Druid Circles", 0), (2, "Circle of Tides", 0), (2, "Circle of Embers", 0),
               (0, "Spells", 1), (0, "Appendix B", 1)]
    shelf("circles", make_pdf(pages, outline))
    index(shelf)
    by = {r["name"]: r["excerpt"] for r in rows("circles")}
    assert by["Circle of Tides"] == "Druids of the tide who heal the shore."
    assert "Embers" not in by["Circle of Tides"] and "Tides" not in by["Circle of Embers"]
    assert "Ember Ward" not in by["Tide Pull"] and "Appendix" not in by["Ember Ward"]
    assert len(by["Ember Ward"].split()) == 30                                       # its own text is not cut short


def test_library_options_noisy_scanned_style_lines(shelf):
    pages = [["Page header", "» Tidewalker |", "Sea-kin of the outer isles.",
              "Creature Type. Humanoid", "Size. Medium", "Speed. 30 feet.", "Languages. Common."],
             ["S t o r m  S i n g e r", "Prerequisite: Charisma 13 or higher", "A voice that carries over waves."]]
    shelf("scanbook", make_pdf(pages))
    index(shelf)
    assert names("scanbook", "race") == ["Tidewalker"]
    assert names("scanbook", "feat") == ["Storm Singer"]


def test_library_options_a_word_in_body_text_or_an_srd_name_is_no_option(shelf):
    pages = [["Notes", "Feats and races are described elsewhere in the book, as are the paths of old.",
              "Dwarf", "Creature Type. Humanoid", "Size. Medium", "Speed. 25 feet.", "Languages. Common and Dwarvish."]]
    shelf("plainbook", make_pdf(pages))
    index(shelf)
    assert rows("plainbook") == []                                                     # (Dwarf is an SRD race)


def test_library_options_rebuild_once_by_version_and_a_failure_is_not_retried(shelf, monkeypatch):
    shelf("fenbook", no_outline_book())
    index(shelf)
    n = len(rows("fenbook"))
    assert n > 0
    with library._connect() as conn:
        conn.execute("DELETE FROM options")
        conn.execute("UPDATE books SET options_ver = 0")                              # indexed by an older rule
    index(shelf)
    assert len(rows("fenbook")) == n
    with library._connect() as conn:
        assert conn.execute("SELECT options_ver FROM books").fetchone()[0] == library.OPTIONS_VERSION
        conn.execute("DELETE FROM options")
    index(shelf)
    assert rows("fenbook") == []                                                       # same version: not rebuilt again
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise ValueError("odd book")

    monkeypatch.setattr(guidebook, "extract_options", boom)
    with library._connect() as conn:
        conn.execute("UPDATE books SET options_ver = 0")
    index(shelf)
    index(shelf)
    assert len(calls) == 1                                                             # reported, not retried forever
    with library._connect() as conn:
        assert conn.execute("SELECT options_ver FROM books").fetchone()[0] == library.OPTIONS_VERSION


# --- round 7 review fixes: false positives of the text rules, tidy, and a failing rebuild ---------------------

def test_library_options_a_class_word_does_not_turn_later_factions_into_subclasses(shelf):
    pages = [["Wizard", "Elminster is a wizard of great renown."],
             ["Factions", "Order of the Silver Hand", "A knightly order that guards the roads and the passes of the north.",
              "Way of the Merchant", "Traders who follow the old routes across the sea and bargain hard.",
              "Fey Patron", "A mysterious figure who gives gifts to the lost."],
             ["Travel", "School of Hard Knocks", "Where the common folk learn their trades from sun to sun."]]
    shelf("setting", make_pdf(pages))
    index(shelf)
    assert names("setting", "subclass") == []


def test_library_options_subclasses_under_their_class_heading_are_still_found(shelf):
    pages = [["Cleric", "Clerics serve a god and draw on its power to heal and to smite."],
             ["Cleric Domains", "Tide Domain", "Servants of the sea keep ships safe and drown their enemies.",
              "Ember Domain", "Keepers of the hearth warm the cold and burn the wicked."]]
    shelf("cleric", make_pdf(pages))
    index(shelf)
    assert names("cleric", "subclass") == ["Tide Domain", "Ember Domain"]


def test_library_options_prose_or_a_monsters_stat_lines_are_not_a_race(shelf):
    pages = [["Bestiary", "Goblin Boss", "Medium humanoid (goblinoid), neutral evil",
              "Armor Class 17", "Hit Points 21", "Speed 30 ft.", "Languages Common, Goblin", "Alignment", "Size",
              "Darkvision 60 ft.", "Challenge 1"],
             ["Travelling", "Size of the Party", "The size of a party changes how fast it moves.",
              "Speed of Travel", "Languages are tricky.", "Age of Sail", "Alignment shifts slowly."]]
    shelf("monsters", make_pdf(pages))
    index(shelf)
    assert names("monsters", "race") == []


def test_library_options_a_feat_chapters_own_subheadings_are_not_feats(shelf):
    pages = [["Feats", "Gaining a Feat", "Some prose that explains the thing in running text form here.",
              "Alert", "Always on the lookout for danger, you gain these benefits as long as you wait.",
              "Sharp Eye", "Your eyes pick out small things that others miss in poor light and at range.",
              "Quick Hands", "Your fingers move faster than the eye can follow when you reach for a tool.",
              "Multiple Feats", "You can take a feat more than once only if it says so in the text."]]
    shelf("featchap", make_pdf(pages, [(0, "Feats", 0)]))
    index(shelf)
    assert names("featchap", "feat") == ["Alert", "Sharp Eye", "Quick Hands"]


def test_library_options_a_class_or_feature_prerequisite_alone_is_not_a_feat(shelf):
    pages = [["Notes", "Combat Superiority", "Prerequisite: Fighter", "Use maneuvers.",
              "Spell Mastery", "Prerequisite: Spellcasting feature", "Master a spell.",
              "Lamp Keeper", "Prerequisite: Wisdom 13 or higher", "You tend flames well."]]
    shelf("prereq", make_pdf(pages))
    index(shelf)
    assert names("prereq", "feat") == ["Lamp Keeper"]


def test_library_options_srd_subrace_short_names_are_not_repeated(shelf):
    pages = [["Races", "Lightfoot", "Ability Score Increase. Your Charisma score increases by 1.",
              "Size. Small", "Speed. 25 feet.", "Languages. Common and Halfling."]]
    shelf("subrace", make_pdf(pages))
    index(shelf)
    assert names("subrace", "race") == []


def test_library_options_tidy_keeps_table_rows_and_sentences():
    assert guidebook._tidy("Cantrips 2 2 3 3") == "Cantrips 2 2 3 3"
    assert guidebook._tidy("X marks the spot, said the guide.") == "X marks the spot, said the guide."
    assert guidebook._tidy("H e a l e r") == "Healer"
    assert guidebook._tidy("T he Reed Folk") == "The Reed Folk"


def test_library_options_a_failing_rebuild_keeps_the_old_options(shelf, monkeypatch):
    shelf("fenbook", no_outline_book())
    index(shelf)
    n = len(rows("fenbook"))
    assert n > 0

    def boom(*a, **k):
        raise ValueError("odd book")

    monkeypatch.setattr(guidebook, "extract_options", boom)
    with library._connect() as conn:
        conn.execute("UPDATE books SET options_ver = 0")
    index(shelf)
    assert len(rows("fenbook")) == n                                                   # the old rows stay
    with library._connect() as conn:
        reason = conn.execute("SELECT reason FROM books").fetchone()[0]
    assert "ValueError" in reason
