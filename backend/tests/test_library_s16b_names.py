"""The names the turn's passages use are handed to the DM (read from the passages of that turn, nothing stored)."""

from app import campaign_library, setting_lore
from tests.test_library_lore import client, dm, root  # noqa: F401  (fixtures)


def test_library_passage_names_are_mid_sentence_capitalised_words_not_stat_block_words():
    text = ("The party reaches Brindlemarch at dusk. Warden Orlo waits by the gate with Brindlemarch's keys. "
            "Armor Class 12. Hit Points 9. A hungry wolf bays; a lone Marta hides. Marta fears the tower.")
    names = campaign_library.passage_names(text)
    assert names[0] == "Brindlemarch" and "Marta" in names and "Orlo" in names      # the possessive counts for its owner
    assert "Warden" in names and "Armor" not in names                                  # an opener counts when it is not an ordinary word
    assert "Armor" not in names and "Class" not in names and "Hit" not in names and "Points" not in names
    assert "The" not in names and "Brindlemarch's" not in names


def test_library_passage_names_are_capped_and_empty_text_gives_none():
    assert campaign_library.passage_names("") == []
    text = " ".join(f"saw Name{c}x" for c in "abcdefghijklmnop")
    many = "They saw " + ", ".join(f"Nome{c}xx" for c in "abcdefghijklmnop") + "."
    assert len(campaign_library.passage_names(many, limit=5)) == 5


def test_library_lore_instruction_asks_for_the_place_by_name():
    assert "name the place" in setting_lore.INSTRUCTION


def test_library_passage_names_sentence_opening_adverbs_are_not_names():
    text = "Several guards fled. Suddenly the bridge fell. Meanwhile Marta waited. Inside, Orlo slept near Marta."
    names = campaign_library.passage_names(text)
    assert "Marta" in names and "Orlo" in names
    assert not {"Several", "Suddenly", "Meanwhile", "Inside"} & set(names)


def _lore_tail(monkeypatch, names):
    from tests import test_library_lore as t
    monkeypatch.setattr(campaign_library, "passage_names", lambda text, limit=8: list(names)[:limit])
    return t


def test_library_lore_tail_lists_other_names_without_the_places_words_and_at_most_five(client, dm, monkeypatch):
    t = _lore_tail(monkeypatch, ["Saltreach", "Fen", "Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf"])
    script, sent = dm
    c = t.new_campaign(client)
    script.append("Reeds hiss.")
    t.play(client, c["id"], "We wade into Saltreach Fen at dawn")
    lore = t.lore_of(t.last_user(sent[0]))
    tail = lore.split("Other names these passages use: ", 1)[1].split(".\n", 1)[0]
    listed = tail.split(", ")
    assert len(listed) == 5 and "Saltreach" not in listed and "Fen" not in listed and listed[0] == "Alpha"


def test_library_lore_tail_is_absent_when_the_passages_name_nothing_else(client, dm, monkeypatch):
    t = _lore_tail(monkeypatch, [])
    script, sent = dm
    c = t.new_campaign(client)
    script.append("Reeds hiss.")
    t.play(client, c["id"], "We wade into Saltreach Fen at dawn")
    assert "Other names these passages use" not in t.lore_of(t.last_user(sent[0]))
