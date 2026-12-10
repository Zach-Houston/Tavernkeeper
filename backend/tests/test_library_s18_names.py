"""s18: the setting lore and the bridge close with the names the reply must use (read from the turn's own text)."""

from app import adventure_chain as chain
from tests.test_library_chain import card, choose, client, dm, events, finish, last_user, offers, root, start  # noqa: F401


def test_library_lore_instruction_forbids_renaming_and_asks_for_a_full_answer():
    from app import setting_lore
    text = setting_lore.INSTRUCTION
    assert "name the place" in text and "never rename the place" in text and "Never invent a name" in text
    assert "full answer" in text


def test_library_bridge_names_lists_old_story_and_new_opening_names_and_the_title():
    bridge = {"kind": "adventure", "title": "The Hollow Crown"}
    out = chain.bridge_names(bridge, True, "the last place was Millbrook; people: Marta, Orlo; the story ended: ...",
                             "Captain Brenna waits at Crownwatch with Brenna's guards.")
    assert out.startswith("Your bridge must name:")
    assert "Marta" in out and "Orlo" in out and "Brenna" in out and "Crownwatch" in out
    assert "The Hollow Crown" in out and "Invent no other names" in out


def test_library_bridge_names_uses_the_title_when_the_opening_names_nothing_and_never_when_library_is_off():
    bridge = {"kind": "adventure", "title": "The Hollow Crown"}
    out = chain.bridge_names(bridge, True, "people: Marta", "the day is grey and a cold wind blows")
    assert "by its title" in out and "The Hollow Crown" in out
    off = chain.bridge_names(bridge, False, "people: Marta", "")
    assert "Hollow" not in off and "Marta" in off


def test_library_bridge_names_for_a_road_has_only_the_old_story_and_is_empty_with_nothing_to_name():
    out = chain.bridge_names({"kind": "road"}, True, "people: Marta", "Brenna waits at Crownwatch.")
    assert "Marta" in out and "Brenna" not in out and "new adventure" not in out
    assert chain.bridge_names({"kind": "road"}, True, "", "") == ""


def test_library_bridge_block_ends_with_the_names_line_after_the_passages(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script.append("A courier rides in.")
    events(choose(client, c["id"], crown["id"]))
    text = last_user(dm.sent[-1])
    assert "Your bridge must name:" in text
    assert text.rfind("Your bridge must name:") > text.find("[page ")        # after the passages: the freshest text
    assert text.rstrip().endswith("Invent no other names for them.")
