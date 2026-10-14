import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import consistency, db, engine, main, ollama, prompts
from app.content import load_template

CTX = 32768


@pytest.fixture
def campaign(tmp_path):
    db.init(tmp_path / "ctx.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


def msg(i, role, content):
    return {"id": i, "campaign_id": 1, "role": role, "content": content, "data": {}}


def run(coro):
    return asyncio.run(coro)


def prepare(cid):
    return engine.prepare_request(db.get_campaign(cid), db.list_messages(cid), CTX)


# --- append-only requests (Ollama prompt cache) ---------------------------------------------

def test_each_request_extends_the_previous_one(campaign):
    cid = campaign["id"]
    db.add_message(cid, "dm", "Dusk falls over Briarhollow.")
    db.add_message(cid, "player", "I enter the Crooked Lantern.")
    first = prepare(cid)
    assert "## Campaign state" in first[0]["content"]
    # Every new player message carries a short codex reminder right before the DM writes.
    assert first[-1]["content"].startswith("<dm-update>")
    assert "Creatures Rowan Hale knows: Goblins, Wolves." in first[-1]["content"]
    assert "## Notebook changes" not in first[-1]["content"]

    # Between turns the keeper and the DM's tags change the notebook and the sheet.
    db.add_message(cid, "dm", "Marta waves you over. A goblin's arrow grazes you. [[damage 3 piercing]]")
    db.update_campaign(cid, {"character": dict(campaign["character"], hp=9)})
    db.set_snapshot_text("notebooks", cid, campaign["notebook"] + "\n- Hooded stranger: Snitch, spying for Grukk.")
    db.add_message(cid, "player", "I duck behind the bar.")
    second = prepare(cid)

    assert second[: len(first)] == first  # nothing earlier changed, so the cache covers it all
    update = second[-1]["content"]
    assert update.startswith("<dm-update>") and update.endswith("I duck behind the bar.")
    assert "- [Foreshadowing] Hooded stranger: Snitch, spying for Grukk." in update
    assert "HP 9/12" in update and "## Campaign state" not in update

    # The update is stored on the message, so it renders identically from now on.
    db.add_message(cid, "dm", "The arrow thunks into the bar top.")
    db.add_message(cid, "player", "I look for the archer.")
    third = prepare(cid)
    assert third[: len(second)] == second
    assert third[-1]["content"].endswith("I look for the archer.")
    assert "## Notebook changes" not in third[-1]["content"] and "HP " not in third[-1]["content"]  # no changes
    assert prepare(cid) == third  # a regenerate rebuilds the exact same request


def test_snapshot_refreshes_when_updates_pile_up_or_campaign_changes(campaign, monkeypatch):
    cid = campaign["id"]
    db.add_message(cid, "player", "I look around.")
    first = prepare(cid)
    base = engine.load_prompt_snapshot(cid)["base"]

    monkeypatch.setattr(prompts, "DELTA_LIMIT_TOKENS", 10)
    for i in range(2):
        db.add_message(cid, "dm", f"Scene {i}.")
        db.update_campaign(cid, {"character": dict(campaign["character"], hp=11 - i)})
        db.add_message(cid, "player", f"I keep going {i}.")
        prepare(cid)
    snap = engine.load_prompt_snapshot(cid)
    assert snap["base"] > base and "HP 10/12" in snap["sections"][2][1]  # rebuilt with the new state

    monkeypatch.setattr(prompts, "DELTA_LIMIT_TOKENS", 2500)
    db.update_campaign(cid, {"journal": "Rowan never uses fire."})
    db.add_message(cid, "dm", "Scene x.")
    db.add_message(cid, "player", "Onward.")
    latest = prepare(cid)
    assert "Rowan never uses fire." in latest[0]["content"] and latest[0] != first[0]


def test_rewind_drops_the_snapshot_and_updates(campaign):
    cid = campaign["id"]
    db.add_message(cid, "player", "Hello.")
    prepare(cid)
    dm = db.add_message(cid, "dm", "Hi.")
    db.update_campaign(cid, {"character": dict(campaign["character"], hp=5)})
    p2 = db.add_message(cid, "player", "Ouch.")
    prepare(cid)
    assert db.get_message(p2["id"])["data"]["ctx"]["delta"]
    engine.rewind(cid, dm["id"])
    assert engine.load_prompt_snapshot(cid)["base"] < dm["id"]
    engine.rewind(cid, 1)
    assert engine.load_prompt_snapshot(cid) is None


# --- relevance filtering ------------------------------------------------------------------------

def test_bestiary_roster_always_full_blocks_when_in_scene(campaign):
    cid = campaign["id"]
    system = prompts.system_prompt(campaign)
    assert "- Zombie (CR 1/4, 50 XP): AC 8, HP 22, speed 20 ft.; Slam +3 (1d6+1)" in system
    assert "### " not in system.split("## Bestiary roster")[1].split("\n## ")[0]

    db.add_message(cid, "player", "I order an ale.")
    calm = prepare(cid)[0]["content"]
    assert "### Goblin" in calm  # the notebook's plans mention goblins
    assert "### Zombie" not in calm and "### Wight" not in calm

    db.add_message(cid, "dm", "Two zombies lurch out of the fog toward the palisade.")
    db.add_message(cid, "player", "I draw my sword.")
    update = prepare(cid)[-1]["content"]
    assert "## Stat blocks for creatures now in the scene\n### Zombie" in update and "### Wight" not in update

    db.add_message(cid, "dm", "The zombies keep coming.")
    db.add_message(cid, "player", "I strike the nearest zombie.")
    assert "### Zombie" not in prepare(cid)[-1]["content"]  # already sent; not repeated


def test_mentions_uses_whole_words():
    words = set(prompts._words("We walked through the orchard past old Hollis."))
    phrase = prompts._phrase("We walked through the orchard past old Hollis.")
    assert not prompts.mentions("Orc", words, phrase)
    assert prompts.mentions("Reeve Hollis Tamsworth", words, phrase)
    assert prompts.mentions("Goblins", set(prompts._words("a goblin")), prompts._phrase("a goblin"))


def test_large_codex_and_minds_are_filtered(campaign):
    people = "\n".join(f"- Villager {i:02d} Name{i:02d}: " + "A long description of this person. " * 6
                       for i in range(40))
    minds = "\n".join(f"- Npc{i:02d} Person: Attitude: indifferent. Knows: " + "many things. " * 10
                      for i in range(20))
    c = dict(campaign, codex="## People\n" + people + "\n## Lore\n- Lantern Night: lanterns keep the dead asleep.",
             notebook=campaign["notebook"].replace("## NPC minds", "## NPC minds\n" + minds))
    state = prompts.build_messages(c, [msg(1, "player", "I ask Name07 and Npc03 about Lantern Night.")], CTX)[0]["content"]
    assert "- Villager 07 Name07: A long description" in state
    assert "- Villager 08 Name08: A long" not in state and "Villager 08 Name08" in state  # listed as also known
    assert "- Lantern Night: lanterns keep the dead asleep." in state
    assert "- Npc03 Person: Attitude" in state and "- Npc04 Person: Attitude" not in state
    assert "NPC minds not shown" in state and "Npc04 Person" in state


# --- recall ---------------------------------------------------------------------------------------

def long_history():
    history = [msg(1, "dm", "A halfling bard named Pip sings about the Silver Weir, where his sister drowned.")]
    for i in range(2, 80, 2):
        history.append(msg(i, "player", f"I keep walking north, turn {i}."))
        history.append(msg(i + 1, "dm", f"The road winds on through the hills, mile {i}."))
    return history


def test_recall_brings_back_old_moments(campaign):
    c = dict(campaign, chronicle="## Story so far\n- Rowan travelled north.", chronicle_through=60)
    history = long_history() + [msg(100, "player", "I ask whether Pip ever learned what happened at the Silver Weir.")]
    newest = prompts.build_messages(c, history, CTX)[-1]["content"]
    assert "## Earlier moments that may be relevant" in newest
    assert "[DM, message 1] A halfling bard named Pip sings about the Silver Weir" in newest

    plain = long_history() + [msg(100, "player", "I keep walking north.")]
    assert prompts.RECALL_HEADING not in str(prompts.build_messages(c, plain, CTX))


def test_recall_lands_in_the_update_between_snapshots(campaign):
    cid = campaign["id"]
    db.add_message(cid, "dm", "A halfling bard named Pip sings about the Silver Weir.")
    for i in range(30):
        db.add_message(cid, "player", f"I keep walking north, turn {i}.")
        db.add_message(cid, "dm", f"The road winds on, mile {i}.")
    db.add_snapshot("chronicles", cid, db.list_messages(cid)[-10]["id"], "## Story so far\n- Walked north.")
    prepare(cid)  # snapshot after the chronicle condensed
    db.add_message(cid, "player", "What was it Pip sang about the Silver Weir?")
    update = prepare(cid)[-1]["content"]
    assert update.startswith("<dm-update>") and "Pip sings about the Silver Weir" in update


def test_recall_ignores_messages_still_in_view(campaign):
    history = [msg(1, "dm", "Pip the bard sings."), msg(2, "player", "I ask Pip to sing again.")]
    assert prompts.RECALL_HEADING not in str(prompts.build_messages(campaign, history, CTX))


# --- context meter ------------------------------------------------------------------------------

def test_context_report_and_endpoint(tmp_path, monkeypatch):
    db.init(tmp_path / "api.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)

    async def chat_stream(settings, messages, temperature=None, schema=None, stats=None):
        if stats is not None:
            stats.update(prompt_eval_count=12000, prompt_eval_cached_count=11000, prompt_eval_duration=4e8)
        yield "Dusk falls over Briarhollow. What do you do?"

    async def chat(settings, messages, temperature=None, schema=None):
        return "{}"

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "chat", chat)
    with TestClient(main.app) as client:
        cid = client.post("/api/campaigns", json={"template_id": "briarhollow"}).json()["id"]
        client.post(f"/api/campaigns/{cid}/turn", json={})
        report = client.get(f"/api/campaigns/{cid}/context").json()
        assert client.get(f"/api/campaigns/{cid}/settled").json()["id"] == cid
    labels = [p["label"] for p in report["parts"]]
    assert labels[:2] == ["Role and protocols", "Rules reference"]
    assert {"Snapshot: Notebook", "Snapshot: Character sheet", "Snapshot: Codex",
            "State updates since the snapshot", "Room for the reply"} <= set(labels)
    assert report["used"] == sum(p["tokens"] for p in report["parts"]) and report["num_ctx"] == 32768
    assert {p["kind"] for p in report["parts"]} == {"stable", "snapshot", "turn", "history", "reserve"}
    assert report["last_reply"]["prompt_eval_cached_count"] == 11000


# --- consistency check ------------------------------------------------------------------------

def test_consistency_check_fixes_and_reports(campaign, monkeypatch):
    seen = []

    async def chat(settings, messages, temperature=None, schema=None):
        seen.append(messages)
        assert schema == consistency.SCHEMA
        return json.dumps({"issues": [
            {"document": "notebook", "section": "offscreen", "name": "grukk two-teeth",
             "problem": "Grukk died at the hollow but is still scheming.", "action": "remove", "text": ""},
            {"document": "codex", "section": "people", "name": "Bram Holt",
             "problem": "Rowan already found Bram alive.", "action": "rewrite",
             "text": "Rowan's shield-brother; rescued from Cragtooth Hollow, Day 2. (Source: Found him there.)"},
            {"document": "codex", "section": "people", "name": "Nobody Real",
             "problem": "Made up.", "action": "remove", "text": ""},
            {"document": "notebook", "section": "threads", "name": "The missing villagers",
             "problem": "Bram was rescued.", "action": "rewrite",
             "text": "- The missing villagers: Bram rescued by Rowan; Lissa still in the barrow."},
        ]})

    monkeypatch.setattr(ollama, "chat", chat)
    cid = campaign["id"]
    last = db.add_message(cid, "dm", "Grukk falls. You cut Bram free of his cage.", {})
    report = run(consistency.run(cid))

    assert [i["applied"] for i in report["issues"]] == [True, True, False, True]
    c = db.get_campaign(cid)
    # A model that repeats "- Name:" inside the text doesn't get the name written twice.
    assert "- The missing villagers: Bram rescued by Rowan; Lissa still in the barrow." in c["notebook"]
    assert "Grukk Two-Teeth: holding Cragtooth Hollow" not in c["notebook"]
    assert "- Bram Holt: Rowan's shield-brother; rescued from Cragtooth Hollow" in c["codex"]
    assert json.loads(c["audit"])["through"] == last["id"]
    assert "allowed to be wrong" in seen[0][0]["content"]  # false beliefs aren't errors

    engine.rewind(cid, last["id"])
    c = db.get_campaign(cid)
    assert c["audit"] == "" and "Grukk Two-Teeth: holding" in c["notebook"]


def test_consistency_due():
    base = {"audit_through": 0, "chronicle_through": 0}
    dms = [msg(i, "dm", "x") for i in range(1, 10)]
    assert not consistency.due(base, dms)
    assert consistency.due(base, dms + [msg(10, "dm", "x")])
    assert consistency.due(dict(base, chronicle_through=5), dms[:2])  # history was just condensed
    assert not consistency.due({"audit_through": 9, "chronicle_through": 5}, dms)
