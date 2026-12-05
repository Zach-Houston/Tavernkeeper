"""Rules suite: the engine and API around the rules. The DM is a scripted stand-in (no model call);
what's under test is that the app, not the DM, runs death saves and concentration saves, reports
refused casts, and rolls its sheet changes back with Rewind and Regenerate."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import builder, db, engine, main, ollama
from app.character import Character
from app.content import load_template

from .rules_support import Scripted, fighter, wizard


def run(gen):
    async def collect():
        return [e async for e in gen]
    return asyncio.run(collect())


@pytest.fixture
def game(tmp_path, monkeypatch):
    """A briarhollow campaign with a scripted DM. Returns (campaign id, DM replies, prompts sent)."""
    db.init(tmp_path / "t.sqlite3")
    camp = db.create_campaign(load_template("briarhollow"))
    db.update_settings({"auto_checks": False, "agency_check": False})
    replies: list[str] = []
    sent: list[list[dict]] = []

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        sent.append(messages)
        yield replies.pop(0)

    async def chat(settings, messages, temperature=None, schema=None):
        return "{}"

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    return camp["id"], replies, sent


def set_hero(cid, c: Character):
    db.update_campaign(cid, {"character": c.dump()})


def hero(cid) -> Character:
    return Character.model_validate(db.get_campaign(cid)["character"])


def last_dm(cid):
    return [m for m in db.list_messages(cid) if m["role"] == "dm"][-1]


def targets(msg):
    return [(r["kind"], r["target"], r.get("purpose", "")) for r in msg["data"]["requests"]]


# --- the app asks for death saves ----------------------------------------------------------------

def test_rules_death_save_is_requested_when_the_dm_turn_ends_at_zero_hp(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies.append("The goblin raises its blade over you. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    assert targets(last_dm(cid)) == [("save", "Death", "")]


def test_rules_the_dm_writing_its_own_death_save_gets_no_second_one(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies.append("You hover at the edge. [[save Death]]")
    run(engine.player_turn(cid, "I lie still."))
    assert targets(last_dm(cid)) == [("save", "Death", "")]


def test_rules_dropping_to_zero_in_a_reply_asks_for_a_death_save(game):
    cid, replies, _ = game
    replies.append("The ogre's club lands. [[damage 20 bludgeoning]] You fall. What do you do?")
    run(engine.player_turn(cid, "I charge the ogre."))
    assert hero(cid).hp == 0
    assert targets(last_dm(cid)) == [("save", "Death", "")]


@pytest.mark.parametrize("state", ["healthy", "stable", "dead"])
def test_rules_no_death_save_for_a_hero_who_is_fine_stable_or_dead(game, state):
    cid, replies, _ = game
    c = fighter()
    if state == "stable":
        c.hp, c.stable = 0, True
    if state == "dead":
        c.hp, c.dead = 0, True
    set_hero(cid, c)
    replies.append("Silence. What do you do?")
    run(engine.player_turn(cid, "I wait."))
    assert last_dm(cid)["data"]["requests"] == []


def test_rules_no_death_save_in_the_middle_of_a_chain_of_monster_rolls(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies.append("The goblin stabs again. [[roll 1d20+4 | Goblin scimitar vs AC 0]]")
    replies.append("It misses. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    dms = [m for m in db.list_messages(cid) if m["role"] == "dm"]
    assert dms[0]["data"]["requests"] == []
    assert targets(dms[-1]) == [("save", "Death", "")]


def test_rules_a_death_save_roll_updates_the_sheet_and_the_dm_continues(game):
    cid, replies, _ = game
    set_hero(cid, fighter(hp=0, conditions=["Unconscious"]))
    replies.append("You hover at the edge. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    dm = last_dm(cid)
    replies.append("A hand grips your collar. What do you do?")
    events = run(engine.player_turn(cid, resolve={"message_id": dm["id"], "index": 0}))
    assert any(e["type"] == "character" for e in events)
    roll_msg = [m for m in db.list_messages(cid) if m["role"] == "roll"][0]
    assert roll_msg["data"]["label"] == "Death saving throw" and roll_msg["data"]["state_before"]
    c = hero(cid)
    assert c.death_saves.successes + c.death_saves.failures >= 1 or c.hp == 1
    assert roll_msg["data"]["death"]["outcome"] in ("pending", "revived", "stable", "dead")


def test_rules_rewinding_a_death_save_restores_the_sheet(game):
    cid, replies, _ = game
    c = fighter(hp=0, conditions=["Unconscious"])
    c.death_saves.failures = 1
    set_hero(cid, c)
    replies.append("You hover at the edge. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    dm = last_dm(cid)
    msg = engine.resolve_pending(db.get_campaign(cid), dm["id"], 0, Scripted(2))  # a failure
    assert hero(cid).death_saves.failures == 2
    engine.rewind(cid, msg["id"])
    assert hero(cid).death_saves.failures == 1
    assert not db.get_message(dm["id"])["data"]["requests"][0].get("resolved")  # it can be rolled again


def test_rules_regenerating_the_dm_turn_undoes_its_damage_and_death_save_request(game):
    cid, replies, _ = game
    replies.append("The ogre's club lands. [[damage 20 bludgeoning]] You fall. What do you do?")
    run(engine.player_turn(cid, "I charge the ogre."))
    assert hero(cid).hp == 0
    engine.rewind_for_regenerate(cid)
    assert hero(cid).hp == 12 and not hero(cid).dead
    assert [m["role"] for m in db.list_messages(cid)] == ["player"]


def test_rules_death_save_through_the_regular_turn_endpoint_stabilizes(game):
    cid, replies, _ = game
    c = fighter(hp=0, conditions=["Unconscious"])
    c.death_saves.successes = 2
    set_hero(cid, c)
    replies.append("You hover at the edge. What do you do?")
    run(engine.player_turn(cid, "I lie still."))
    dm = last_dm(cid)
    engine.resolve_pending(db.get_campaign(cid), dm["id"], 0, Scripted(15))
    assert hero(cid).stable and hero(cid).hp == 0
    replies.append("Your breathing steadies. What do you do?")
    run(engine.run_dm(cid))
    assert last_dm(cid)["data"]["requests"] == []  # stable: no further death save


# --- the app asks for concentration saves --------------------------------------------------------

def test_rules_damage_while_concentrating_asks_for_a_con_save(game):
    cid, replies, _ = game
    set_hero(cid, fighter(concentration="Bless", hp=40, max_hp=40))
    replies.append("The arrow bites your shoulder. [[damage 30 piercing]] What do you do?")
    run(engine.player_turn(cid, "I hold my ground."))
    dm = last_dm(cid)
    req = dm["data"]["requests"][0]
    assert (req["kind"], req["target"], req["dc"], req["purpose"], req["spell"]) == ("save", "Constitution", 15, "concentration", "Bless")
    # Failing the save drops the spell, and Rewind brings it back.
    roll = engine.resolve_pending(db.get_campaign(cid), dm["id"], 0, Scripted(1))
    assert hero(cid).concentration == "" and "Concentration on Bless ends" in roll["content"]
    engine.rewind(cid, roll["id"])
    assert hero(cid).concentration == "Bless"
    roll = engine.resolve_pending(db.get_campaign(cid), dm["id"], 0, Scripted(1))  # the request was never consumed
    assert roll["data"]["success"] is False


def test_rules_each_damage_tag_gets_its_own_save_and_death_cancels_the_save(game):
    cid, replies, _ = game
    set_hero(cid, fighter(concentration="Bless", hp=40, max_hp=40))
    replies.append("Two arrows. [[damage 4 piercing]] [[damage 6 piercing]] What do you do?")
    run(engine.player_turn(cid, "I hold my ground."))
    assert [r["dc"] for r in last_dm(cid)["data"]["requests"]] == [10, 10]
    set_hero(cid, fighter(concentration="Bless"))
    replies.append("A killing blow. [[damage 15 piercing]] What do you do?")
    run(engine.player_turn(cid, "I hold my ground."))
    assert targets(last_dm(cid)) == [("save", "Death", "")] and hero(cid).concentration == ""


# --- refused tags reach the DM ----------------------------------------------------------------------

def test_rules_refused_cast_is_reported_in_the_next_dm_update(game):
    cid, replies, sent = game
    c = wizard()
    for s in c.spell_slots:
        s.remaining = 0
    set_hero(cid, c)
    replies.append("Your fingers sketch the sigil. [[cast Magic Missile]] What do you do?")
    run(engine.player_turn(cid, "I cast magic missile at the ghoul."))
    dm = last_dm(cid)
    change = dm["data"]["changes"][0]
    assert change["ok"] is False and change["refused"] is True and "no 1st-level or higher spell slots left" in change["text"]
    replies.append("The magic sputters. What do you do?")
    run(engine.player_turn(cid, "I step back."))
    prompt = "\n".join(m["content"] for m in sent[-1])
    assert "The app refused: Can't cast Magic Missile" in prompt and "Narrate the attempt failing" in prompt


def test_rules_dm_prompt_documents_the_new_tags_and_app_run_saves():
    from app import prompts
    text = prompts.DM_ROLE
    for tag in ("[[cast ", "[[use ", "[[rest short]]", "[[concentration end]]"):
        assert tag in text
    assert "never narrate a death save" in text.lower() or "never narrate a death save" in text.replace("\n", " ").lower()


# --- sheet actions over the API ------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init(tmp_path / "api.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as c:
        yield c


def new_campaign(client):
    return client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()["id"]


def act(client, cid, **body):
    resp = client.post(f"/api/campaigns/{cid}/sheet-action", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_rules_sheet_action_use_and_restore_a_feature(client):
    cid = new_campaign(client)
    out = act(client, cid, action="use", name="Second Wind")
    assert out["ok"] and out["character"]["resources"][0]["remaining"] == 0
    assert act(client, cid, action="use", name="Second Wind")["ok"] is False  # refused: none left
    out = act(client, cid, action="restore", name="Second Wind")
    assert out["ok"] and out["character"]["resources"][0]["remaining"] == 1
    msgs = client.get(f"/api/campaigns/{cid}/messages").json()
    assert [m["role"] for m in msgs] == ["roll", "roll"]  # the refusal recorded nothing


def test_rules_sheet_action_short_and_long_rest_and_the_dm_sees_them(client):
    cid = new_campaign(client)
    act(client, cid, action="use", name="Second Wind")
    out = act(client, cid, action="short_rest")
    assert out["ok"] and out["character"]["resources"][0]["remaining"] == 1 and "short rest" in out["text"]
    char = client.get(f"/api/campaigns/{cid}").json()["character"]
    char["hp"] = 2
    client.patch(f"/api/campaigns/{cid}", json={"character": char})
    out = act(client, cid, action="long_rest")
    assert out["character"]["hp"] == char["max_hp"] and "long rest" in out["text"]
    from app import prompts
    history = db.list_messages(cid)
    assert any("long rest" in prompts.history_message(m)["content"] for m in history)


def test_rules_sheet_action_hit_die_and_concentration_and_bad_actions(client):
    cid = new_campaign(client)
    assert act(client, cid, action="spend_hit_die")["ok"] is False  # full HP
    assert act(client, cid, action="end_concentration")["ok"] is False  # nothing to end
    assert client.post(f"/api/campaigns/{cid}/sheet-action", json={"action": "dance"}).status_code == 400
    assert client.post("/api/campaigns/999/sheet-action", json={"action": "short_rest"}).status_code == 404
    char = client.get(f"/api/campaigns/{cid}").json()["character"]
    char["hp"] = 1
    char["concentration"] = "Bless"
    client.patch(f"/api/campaigns/{cid}", json={"character": char})
    out = act(client, cid, action="spend_hit_die")
    assert out["ok"] and out["character"]["hp"] > 1 and out["character"]["hit_dice_spent"] == 1
    assert act(client, cid, action="end_concentration")["character"]["concentration"] == ""


def test_rules_sheet_action_is_refused_while_the_dm_is_responding(client):
    cid = new_campaign(client)
    lock = engine.lock_for(cid)

    async def locked_call():
        await lock.acquire()
        try:
            return await asyncio.to_thread(
                client.post, f"/api/campaigns/{cid}/sheet-action", json={"action": "short_rest"})
        finally:
            lock.release()

    assert asyncio.run(locked_call()).status_code == 409
    engine._locks.pop(cid, None)


# --- saved games and new characters ---------------------------------------------------------------------

def test_rules_campaign_saved_by_an_older_version_loads_with_defaults(tmp_path):
    db.init(tmp_path / "old.sqlite3")
    fields = load_template("briarhollow")
    for key in ("resources", "rules_init"):
        fields["character"].pop(key)
    camp = db.create_campaign(fields)
    c = Character.model_validate(camp["character"])
    assert [r.name for r in c.resources] == ["Second Wind"] and c.death_saves.failures == 0
    assert c.spell_slots == [] and not c.dead and not c.stable and c.concentration == ""


def test_rules_sample_campaigns_ship_with_their_features_and_slots():
    assert [r.name for r in Character.model_validate(load_template("briarhollow")["character"]).resources] == ["Second Wind"]
    mage = Character.model_validate(load_template("seventh-lamp")["character"])
    assert [(s.level, s.max) for s in mage.spell_slots] == [(1, 2)] and mage.resources[0].name == "Arcane Recovery"


def test_rules_character_builder_sets_slots_and_features_for_new_heroes():
    base = dict(name="T", race="human", abilities={"strength": 15, "dexterity": 14, "constitution": 13,
                                                    "intelligence": 12, "wisdom": 10, "charisma": 8},
                background_skills=["history", "insight"])
    barb = builder.build(builder.BuildIn(**base, **{"class": "barbarian"}, skills=["athletics", "survival"]))
    assert [(r.name, r.max) for r in barb.resources] == [("Rage", 2)] and barb.spell_slots == []
    cleric = builder.build(builder.BuildIn(
        **base, **{"class": "cleric"}, skills=["medicine", "religion"],
        cantrips=["guidance", "light", "sacred-flame"], spells=["command"]))
    assert [(s.level, s.max, s.remaining) for s in cleric.spell_slots] == [(1, 2, 2)]
