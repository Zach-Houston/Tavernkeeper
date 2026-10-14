import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import db, engine, main, memory, notebook, ollama, prompts
from app.content import load_template


@pytest.fixture
def campaign(tmp_path):
    db.init(tmp_path / "c.sqlite3")
    return db.create_campaign(load_template("briarhollow"))


def test_codex_parse_render_and_apply():
    doc = notebook.parse_codex(
        "## Characters\n- Marta Quell: Innkeeper. (Source: Met her, Day 1.)\n## Monsters\n- Zombie: slow."
    )
    assert doc["people"] == {"Marta Quell": "Innkeeper. (Source: Met her, Day 1.)"}
    assert doc["creatures"] == {"Zombie": "slow."}
    changed = notebook.apply_codex(doc, {"codex": [
        {"section": "people", "name": "marta quell", "text": "Innkeeper; thinks goblins took Lissa.",
         "source": "Told by Marta, the Crooked Lantern, Day 1."},
        {"section": "lore", "name": "Lantern Night", "text": "Lanterns keep the dead asleep.", "source": ""},
    ]})
    assert changed
    assert doc["people"]["Marta Quell"] == (
        "Innkeeper; thinks goblins took Lissa. (Source: Told by Marta, the Crooked Lantern, Day 1.)"
    )
    assert notebook.render_codex(doc).splitlines()[0] == "## People"
    assert not notebook.apply_codex(doc, {"codex": []})

    # A source the model also copied into the text isn't doubled.
    notebook.apply_codex(doc, {"codex": [{"section": "places", "name": "Ashby's Remedies",
                                          "text": "Herb shop. (Source: Visited, Day 1.)", "source": "Visited, Day 1"}]})
    assert doc["places"]["Ashby's Remedies"] == "Herb shop. (Source: Visited, Day 1.)"


def test_briarhollow_seeds_codex_and_minds_into_prompt(campaign):
    assert campaign["codex"].startswith("## People") and campaign["codex_through"] == 0
    assert "## NPC minds" in campaign["notebook"]
    system = prompts.system_prompt(campaign)
    assert "check their entry under NPC minds" in system
    reference = prompts.build_messages(campaign, [], 32768)[0]["content"]  # the state snapshot
    assert "## What Rowan Hale knows (the hero's codex)" in reference
    assert "- Bram Holt: Rowan's old shield-brother" in reference
    assert "## NPC minds" in reference


def test_chronicle_no_longer_tracks_people_and_places():
    assert "## People" not in memory.CHRONICLER and "## Places" not in memory.CHRONICLER


def test_keeper_updates_notebook_minds_and_codex_in_one_call(campaign, monkeypatch):
    calls = []

    async def chat(settings, messages, temperature=None, schema=None):
        calls.append(messages)
        assert schema == notebook.UPDATE_SCHEMA
        return json.dumps({
            "time": "",
            "npcs_in_scene": ["Marta Quell", "Corwin Ashby"],
            "minds": [{"name": "corwin ashby", "attitude": "friendly, feigned",
                       "learned": "Rowan sniffed the lamp oil",
                       "believes": "Rowan may suspect the oil.", "wants": ""}],
            "upserts": [],
            "removals": [],
            "codex": [{"section": "people", "name": "Lissa Fenn",
                       "text": "Young shepherd who vanished from the south pasture; the village says goblins took her.",
                       "source": "Told by Marta Quell, Day 1"}],
        })

    monkeypatch.setattr(ollama, "chat", chat)
    cid = campaign["id"]
    db.add_message(cid, "player", "I ask Marta about Lissa, then sniff Corwin's lamp oil.")
    dm = db.add_message(cid, "dm", "Marta says goblins took her. Corwin watches you sniff the oil.", {})
    assert asyncio.run(notebook.update(cid, dm["id"] - 1))
    assert len(calls) == 1  # one model call covers notebook, minds and codex

    c = db.get_campaign(cid)
    # New knowledge is appended to what Corwin already knew; an empty "wants" keeps the old one.
    assert ("- Corwin Ashby: Attitude: friendly, feigned. Knows: Bram was taken by goblins and Lissa is in "
            "the barrow because he took her; nothing yet about Rowan; Rowan sniffed the lamp oil. "
            "Believes: Rowan may suspect the oil. Wants: complete the ritual on Lantern Night and keep any "
            "outsider chasing goblins.") in c["notebook"]
    assert "- Lissa Fenn: Young shepherd who vanished" in c["codex"]
    assert "(Source: Told by Marta Quell, Day 1.)" in c["codex"]
    assert c["codex_through"] == dm["id"] and c["notebook_through"] == dm["id"]
    assert "Current codex (Rowan Hale's knowledge):" in calls[0][-1]["content"]

    engine.rewind(cid, dm["id"])
    c = db.get_campaign(cid)
    assert "Lissa Fenn" not in c["codex"] and "sniffed the lamp oil" not in c["notebook"]


def test_codex_only_change_leaves_notebook_alone(campaign, monkeypatch):
    async def chat(settings, messages, temperature=None, schema=None):
        return json.dumps({"time": "", "upserts": [], "removals": [], "codex": [
            {"section": "creatures", "name": "Shambling grave-corpse",
             "text": "Slow, reeks of the grave, kept coming after a sword cut.", "source": "Fought one, Day 1"}]})

    monkeypatch.setattr(ollama, "chat", chat)
    cid = campaign["id"]
    dm = db.add_message(cid, "dm", "A corpse shambles out of the fog.", {})
    assert asyncio.run(notebook.update(cid, dm["id"] - 1))
    c = db.get_campaign(cid)
    assert c["codex_through"] == dm["id"] and c["notebook_through"] == 0


def test_codex_is_editable_through_the_api(tmp_path, monkeypatch):
    db.init(tmp_path / "api.sqlite3")
    monkeypatch.setattr(main.db, "init", lambda *a, **k: None)
    with TestClient(main.app) as client:
        cid = client.post("/api/campaigns", json={"template_id": "blank"}).json()["id"]
        assert client.get(f"/api/campaigns/{cid}").json()["codex"] == ""
        r = client.patch(f"/api/campaigns/{cid}", json={"codex": "## Lore\n- Dragons: real, apparently."})
        assert r.status_code == 200 and r.json()["codex"].endswith("real, apparently.")
