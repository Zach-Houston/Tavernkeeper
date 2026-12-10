"""s18: the lore block closes with the place to name and the names to use, last in the turn's newest message."""

from tests.test_library_lore import client, dm, lore_of, new_campaign, play, root  # noqa: F401
from tests.test_library_lore import last_user


def test_library_lore_block_ends_with_the_places_to_name_and_the_names_to_use(client, dm):
    script, sent = dm
    c = new_campaign(client)
    script.append("Reeds hiss.")
    play(client, c["id"], "We wade into Saltreach Fen at dawn")
    text = last_user(sent[0])
    tail = text.rstrip().rsplit("\n", 1)[-1]
    assert tail.startswith("In this reply, name Saltreach Fen and use at least")
    assert "invent no other names" in tail
    assert text.rstrip() == text.rstrip().split("## Setting lore (this turn)", 1)[0].rstrip() + "\n\n## Setting lore (this turn)" + lore_of(text)


def test_library_lore_closing_line_is_per_turn_only_never_stored(client, dm):
    script, sent = dm
    c = new_campaign(client)
    script.append("Reeds hiss.")
    play(client, c["id"], "We wade into Saltreach Fen at dawn")
    script.append("Quiet.")
    play(client, c["id"], "We rest a while")
    assert "In this reply, name" not in "\n".join(m["content"] for m in sent[1][:-1])
