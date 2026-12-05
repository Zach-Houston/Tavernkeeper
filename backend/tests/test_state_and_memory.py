import asyncio
import json

import pytest

from app import db, engine, memory, ollama, prompts, state
from app.character import Character
from app.content import load_template


def rowan() -> Character:
    return Character.model_validate(load_template("briarhollow")["character"])


def apply(text: str, c: Character | None = None) -> tuple[Character, list[dict]]:
    return state.apply_tags(text, c or rowan())


def test_damage_temp_hp_and_unconscious():
    c = rowan()
    c.temp_hp = 3
    c, ch = apply("The blade bites. [[damage 5 slashing]]", c)
    assert (c.hp, c.temp_hp) == (10, 0) and ch[0]["ok"]
    assert "3 absorbed" in ch[0]["text"]
    c, ch = apply("[[damage 15]]", c)  # 5 past 0 HP is below max HP, so no instant death
    assert c.hp == 0 and "Unconscious" in c.conditions
    c, ch = apply("[[heal 4]]", c)
    assert c.hp == 4 and "Unconscious" not in c.conditions
    c, _ = apply("[[heal 100]] [[temp hp 5]] [[temp hp 2]]", c)
    assert c.hp == c.max_hp and c.temp_hp == 5


def test_items_drop_add_and_counts():
    c, ch = apply("You let the letter fall into the mud. [[item remove Bram's letter]]")
    assert "Bram's letter" not in c.inventory and ch[0]["text"] == "Lost Bram's letter"
    c, _ = apply("[[item remove torch x2]] [[item add Potion of Healing]] [[item add potion of healing]]", c)
    assert "Torches (8)" in c.inventory
    assert "Potion of Healing (2)" in c.inventory
    c, _ = apply("[[item add Arrows x20]] [[item remove Arrows x20]]", c)
    assert not any(i.startswith("Arrows") for i in c.inventory)
    c, ch = apply("[[item remove Vorpal Sword]]", c)
    assert ch[0]["ok"] is False


def test_gold_conditions_set():
    c, ch = apply("[[gold +25]] [[gold -5 sp]]")
    assert c.gold == 34.5
    c, ch = apply("[[gold -1000]]", c)
    assert c.gold == 34.5 and ch[0]["ok"] is False
    c, _ = apply("[[condition add poisoned]] [[condition add Poisoned]]", c)
    assert c.conditions == ["Poisoned"]
    c, _ = apply("[[condition remove Poisoned]] [[set strength 18]] [[set ac +1]] [[set max hp 15]]", c)
    assert c.conditions == [] and c.abilities["strength"] == 18 and c.ac == 19
    assert c.max_hp == 15 and c.hp == 15


def test_xp_and_level_up():
    c, ch = apply("[[xp 350]]")
    assert c.level == 2 and c.xp == 350 and "Level 2" in ch[0]["text"]
    assert c.max_hp == 12 + 6 + 2 and c.hit_dice == "2d10"  # d10 average 6, CON +2
    c, _ = apply("[[level up]]", c)
    assert c.level == 3 and c.xp == 900


def test_roll_tags_are_not_sheet_tags():
    assert state.parse_tags("[[roll 1d6 | dmg]] [[check Perception DC 10]]") == []


# --- engine + memory with a fake model ---------------------------------------------

@pytest.fixture
def campaign(tmp_path):
    db.init(tmp_path / "t.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


@pytest.fixture
def fake(monkeypatch):
    replies: list[str] = []
    summaries: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        yield replies.pop(0)

    async def chat(settings, messages, temperature=None, schema=None):
        summaries.append(messages)
        return "## Story so far\n- Rowan arrived in Briarhollow."

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return replies, summaries


def run(gen) -> list[dict]:
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


def test_turn_applies_tags_and_rewind_restores(campaign, fake):
    replies, _ = fake
    replies.append("A goblin's arrow grazes you. [[damage 4 piercing]] You drop the letter. [[item remove Bram's letter]]")
    events = run(engine.player_turn(campaign["id"], "I drop the letter and duck."))
    assert any(e["type"] == "character" and e["character"]["hp"] == 8 for e in events)
    c = db.get_campaign(campaign["id"])["character"]
    assert c["hp"] == 8 and "Bram's letter" not in c["inventory"]
    dm = db.list_messages(campaign["id"])[-1]
    assert [x["text"] for x in dm["data"]["changes"]] == ["-4 HP piercing", "Lost Bram's letter"]

    engine.rewind_for_regenerate(campaign["id"])
    c = db.get_campaign(campaign["id"])["character"]
    assert c["hp"] == 12 and "Bram's letter" in c["inventory"]


def test_chronicle_folds_old_messages(campaign, fake):
    replies, summaries = fake
    db.update_settings({"num_ctx": 16384})  # small window so history overflows quickly
    for i in range(40):
        db.add_message(campaign["id"], "player", f"Action {i}: " + "I look around carefully. " * 20)
        db.add_message(campaign["id"], "dm", f"Narration {i}: " + "The fog thickens over the barrow. " * 20)

    c = db.get_campaign(campaign["id"])
    msgs = db.list_messages(campaign["id"])
    batch = memory.plan_fold(c, msgs, 16384)
    assert batch and batch[0]["id"] == msgs[0]["id"]
    assert msgs[len(batch)]["role"] == "player"  # verbatim window starts on a player turn

    run(memory.maybe_fold(campaign["id"]))
    c = db.get_campaign(campaign["id"])
    assert c["chronicle"].startswith("## Story so far") and c["chronicle_through"] == batch[-1]["id"]
    assert "Action 0:" in summaries[0][1]["content"]

    sent = prompts.build_messages(c, db.list_messages(campaign["id"]), 16384)
    assert "## Chronicle" in sent[0]["content"]
    assert all("Action 0:" not in m["content"] for m in sent[1:])

    # Rewinding into summarized history drops that chronicle snapshot.
    engine.rewind(campaign["id"], batch[-1]["id"])
    assert db.get_campaign(campaign["id"])["chronicle"] == ""


def test_bookkeeper_catches_untagged_changes(campaign, monkeypatch):
    from app import notebook

    seen: list[list[dict]] = []

    async def chat(settings, messages, temperature=None, schema=None):
        seen.append(messages)
        assert schema == notebook.UPDATE_SCHEMA  # one keeper call handles the sheet too
        # One real miss, plus a removal of something not in the inventory (dropped, not applied).
        return json.dumps({"time": "", "npcs_in_scene": [], "minds": [], "upserts": [], "removals": [],
                           "codex": [], "sheet_tags": ["item remove Bram's letter", "[[item remove Vorpal Sword]]"]})

    monkeypatch.setattr(ollama, "chat", chat)
    cid = campaign["id"]
    start = db.add_message(cid, "player", "I tear up Bram's letter and buy an ale.")["id"] - 1
    text = "You shred the letter. Marta pours you an ale. [[gold -1]]"
    data, _ = engine._apply_sheet_tags(db.get_campaign(cid), text)
    db.add_message(cid, "dm", text, data)

    assert run_coro(notebook.update(cid, start))
    assert len(seen) == 1 and "Already applied to the sheet: -1 gp" in seen[0][-1]["content"]
    c = db.get_campaign(cid)["character"]
    assert "Bram's letter" not in c["inventory"] and c["gold"] == 9
    dm = db.list_messages(cid)[-1]
    assert [(x["text"], x.get("auto", False)) for x in dm["data"]["changes"]] == [
        ("-1 gp", False), ("Lost Bram's letter", True),
    ]
    # Rewinding the turn restores the sheet from before both the DM's and the bookkeeper's changes.
    engine.rewind(cid, start + 1)
    c = db.get_campaign(cid)["character"]
    assert "Bram's letter" in c["inventory"] and c["gold"] == 10


def test_bookkeeper_never_duplicates_dm_changes():
    from app import bookkeeper

    _, applied = apply("[[gold -2]] [[item remove Bram's letter]] [[condition add Poisoned]] [[damage 7]]")
    proposed = [
        "gold -2", "item remove bram's letter", "condition add poisoned", "damage 7 bludgeoning",
        "heal 3", "item remove Set of bone dice", "condition add Frightened",
    ]
    assert bookkeeper.new_tags(proposed, applied) == ["item remove Set of bone dice", "condition add Frightened"]


def run_coro(coro):
    return asyncio.run(coro)
