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


def test_library_old_story_names_put_names_the_old_chapter_has_first_and_skip_ordinary_words():
    recap = ("the last place was Millbrook; people: Marta, Orlo, Quillan; the story ended: Suddenly Zephra nods and "
             "Quillan and Orlo laugh while Marta waits")
    chapter = "Quillan met Zephra. Quillan spoke. Zephra answered. Zephra left with Quillan."
    ranked = chain.old_story_names(recap, chapter)
    assert set(ranked[:2]) == {"Quillan", "Zephra"}
    assert "Suddenly" not in ranked and len(ranked) <= chain.BRIDGE_OLD_NAMES


def test_library_bridge_names_takes_the_old_chapter_text_only_to_rank_not_to_add_names():
    out = chain.bridge_names({"kind": "road"}, True, "people: Marta, Orlo", "", "Orlo Orlo Hendrik Hendrik")
    assert out.index("Orlo") < out.index("Marta") and "Hendrik" not in out


def test_library_new_adventure_names_need_a_mid_sentence_capital():
    opening = "Quillan waits. Brenna watches the gate. The guards fear Brenna and meet Quillan near Crownwatch Keep."
    out = chain.bridge_names({"kind": "adventure", "title": "T"}, True, "", opening)
    assert "Brenna" in out and "Crownwatch" in out
    only_opener = chain.bridge_names({"kind": "adventure"}, True, "", "Zephra nods. Zephra leaves. Zephra waits.")
    assert "Zephra" not in only_opener


def test_library_bridge_names_for_a_road_has_only_the_old_story_and_is_empty_with_nothing_to_name():
    out = chain.bridge_names({"kind": "road"}, True, "people: Marta", "Brenna waits at Crownwatch.")
    assert "Marta" in out and "Brenna" not in out and "new adventure" not in out
    assert chain.bridge_names({"kind": "road"}, True, "", "") == ""


def test_library_bridge_closing_line_stays_last_after_lore_and_guidebook_text(monkeypatch):
    from app import engine, guidebook, setting_lore
    monkeypatch.setattr(setting_lore, "lore_block", lambda *a, **k: {"text": "## Lore\nA quiet harbour.", "used": []})
    monkeypatch.setattr(guidebook, "turn_text", lambda *a, **k: "## Guidebook\nA spell passage.")
    block = {"text": "## Moving on\nBridge.", "used": [], "state": "ok", "closing": "Your bridge must name:\n- Marta."}
    block = setting_lore.add_to(block, {}, [], None)
    assert block["closing"].startswith("Your bridge must name:")
    text = engine.library_turn_text({}, [], block, None)
    assert text.index("## Lore") < text.index("## Guidebook") < text.rindex("Your bridge must name:")
    assert text.rstrip().endswith("- Marta.")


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
