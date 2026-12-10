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
    lines = lore_of(text).rstrip().splitlines()
    assert lines[-1] == tail                                   # nothing follows the closing line in a lore-only turn
    assert lines[-2].startswith("Other names these passages use:")       # ...and the names line comes right before it
    assert not any(ln.startswith("[") for ln in lines[-2:])    # no passage text after the passages


def test_library_lore_with_no_extra_names_does_not_point_at_names_given_above(client, dm, monkeypatch):
    from app import campaign_library
    monkeypatch.setattr(campaign_library, "passage_names", lambda text, limit=8: [])
    script, sent = dm
    c = new_campaign(client)
    script.append("Reeds hiss.")
    play(client, c["id"], "We wade into Saltreach Fen at dawn")
    lines = lore_of(last_user(sent[0])).rstrip().splitlines()
    assert "Other names" not in "\n".join(lines)
    assert lines[-1].startswith("In this reply, name Saltreach Fen") and "given above" not in lines[-1]
    assert "invent no other names" in lines[-1]


def test_library_lore_closing_line_is_per_turn_only_never_stored(client, dm):
    script, sent = dm
    c = new_campaign(client)
    script.append("Reeds hiss.")
    play(client, c["id"], "We wade into Saltreach Fen at dawn")
    script.append("Quiet.")
    play(client, c["id"], "We rest a while")
    assert "In this reply, name" not in "\n".join(m["content"] for m in sent[1][:-1])
