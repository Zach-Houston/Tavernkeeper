"""The names the turn's passages use are handed to the DM (read from the passages of that turn, nothing stored)."""

from app import campaign_library, setting_lore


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
    assert len(campaign_library.passage_names("They " + text.replace("Name", "Nome"), limit=5)) <= 5


def test_library_lore_instruction_asks_for_the_place_by_name():
    assert "name the place" in setting_lore.INSTRUCTION or "answer from its passage and name the place" in setting_lore.INSTRUCTION
