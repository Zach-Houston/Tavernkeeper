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


def entry(code, section, name):
    return notebook.codex_text(code[section][name])


def test_codex_parse_render_and_apply():
    doc = notebook.parse_codex(
        "## Characters\n- Marta Quell: Innkeeper. (Source: Met her, Day 1.)\n## Monsters\n- Zombie: slow."
    )
    assert doc["people"] == {"Marta Quell": {"summary": "Innkeeper.", "source": "Met her, Day 1", "facts": []}}
    assert entry(doc, "people", "Marta Quell") == "Innkeeper. (Source: Met her, Day 1.)"  # renders unchanged
    assert entry(doc, "creatures", "Zombie") == "slow."
    changed = notebook.apply_codex(doc, {"codex": [
        {"section": "people", "name": "marta quell", "summary": "Innkeeper; thinks goblins took Lissa.",
         "learned": "She thinks goblins took Lissa.", "source": "Told by Marta, the Crooked Lantern, Day 1."},
        {"section": "lore", "name": "Lantern Night", "summary": "Lanterns keep the dead asleep.",
         "learned": "", "source": ""},
    ]}, when="Day 1, dusk")
    assert changed
    # The one-line entry's text becomes its first fact; the new summary replaces it.
    assert notebook.render_codex(doc).splitlines()[:4] == [
        "## People",
        "- Marta Quell: Innkeeper; thinks goblins took Lissa.",
        "  - Met her, Day 1: Innkeeper.",
        "  - Told by Marta, the Crooked Lantern, Day 1: She thinks goblins took Lissa.",
    ]
    # A new entry with nothing in "learned" records its summary as the first fact; no source -> the time.
    assert entry(doc, "lore", "Lantern Night") == "Lanterns keep the dead asleep.\n  - Day 1, dusk: Lanterns keep the dead asleep."
    assert not notebook.apply_codex(doc, {"codex": []})
    assert notebook.parse_codex(notebook.render_codex(doc)) == doc  # round-trips

    # A source the model also copied into the text isn't doubled, nor is a copied "Name:" prefix.
    notebook.apply_codex(doc, {"codex": [{"section": "places", "name": "Ashby's Remedies",
                                          "summary": "Ashby's Remedies: Herb shop. (Source: Visited, Day 1.)",
                                          "learned": "", "source": "Visited, Day 1"}]})
    assert entry(doc, "places", "Ashby's Remedies") == "Herb shop.\n  - Visited, Day 1: Herb shop."


def test_codex_accumulates_facts_across_exchanges():
    doc = notebook.parse_codex("")
    notebook.apply_codex(doc, {"codex": [{"section": "people", "name": "Corwin Ashby",
                                          "summary": "The village herbalist; friendly.",
                                          "learned": "Runs the herb shop by the green.",
                                          "source": "Met him, Day 1"}]})
    # A later exchange: the summary changes, a new fact arrives, and the first fact stays.
    assert notebook.apply_codex(doc, {"codex": [{"section": "people", "name": "corwin ashby",
                                                 "summary": "The herbalist; his lamp oil smells of grave-dirt.",
                                                 "learned": "His lamp oil smells of grave-dirt.",
                                                 "source": "Sniffed it: Day 2"}]})
    assert entry(doc, "people", "Corwin Ashby") == (
        "The herbalist; his lamp oil smells of grave-dirt.\n"
        "  - Met him, Day 1: Runs the herb shop by the green.\n"
        "  - Sniffed it, Day 2: His lamp oil smells of grave-dirt."  # no colon inside a source
    )
    # Repeating a known fact with the same summary changes nothing.
    assert not notebook.apply_codex(doc, {"codex": [{"section": "people", "name": "Corwin Ashby",
                                                     "summary": "The herbalist; his lamp oil smells of grave-dirt.",
                                                     "learned": "his lamp oil smells of grave-dirt",
                                                     "source": "Day 3"}]})
    # The keeper and prompts see only the latest facts once there are many.
    assert notebook.render_codex(doc, 1).splitlines() == [
        "## People", "- Corwin Ashby: The herbalist; his lamp oil smells of grave-dirt.",
        "  - Sniffed it, Day 2: His lamp oil smells of grave-dirt."]


def test_codex_items_section_and_hand_edits():
    doc = notebook.parse_codex(
        "## Magic items\n- Bram's letter: Asks Rowan to come.\n"
        "  - Day 0: Arrived by courier.\n"
        "    with a wax seal\n"  # a wrapped line continues the fact
        "- Silver key: Opens something in the chapel.\n"
        "## Lore\n- Barrows: Old graves."
    )
    assert list(doc["items"]) == ["Bram's letter", "Silver key"]
    assert doc["items"]["Bram's letter"]["facts"] == [{"source": "Day 0", "fact": "Arrived by courier. with a wax seal"}]
    assert "## Items" in notebook.render_codex(doc) and "Items" in notebook.CODEX_SECTIONS.values()
    assert "items" in notebook.UPDATE_SCHEMA["properties"]["codex"]["items"]["properties"]["section"]["enum"]


def test_large_codex_sends_summaries_and_latest_facts():
    facts = "\n".join(f"  - Day {d}: Fact number {d} about this person, told at length." for d in range(1, 9))
    text = "## People\n" + "\n".join(f"- Person {i:02d}: Summary {i}.\n{facts}" for i in range(12))
    view = prompts._codex_view(text, "Rowan", set(), "")
    assert prompts.tokens(text) > prompts.FULL_CODEX_TOKENS
    assert "- Person 03: Summary 3." in view and "Day 8: Fact number 8" in view and "Day 7:" in view
    assert "Day 6:" not in view


def test_codex_delta_lists_only_new_facts():
    old = "## People\n- Marta Quell: Innkeeper.\n  - Day 1: Runs the inn."
    new = old.replace("Innkeeper.", "Innkeeper; scared.") + "\n  - Day 2: She jumps at noises."
    lines = prompts._codex_diff_lines(notebook.parse_codex(old), notebook.parse_codex(new))
    assert lines == ["- [People] Marta Quell: Innkeeper; scared.", "  - Day 2: She jumps at noises."]


def test_consistency_rewrite_keeps_codex_facts():
    doc = notebook.parse_codex("## People\n- Bram Holt: Dead, says Marta.\n  - Told by Marta, Day 1: Bram died.")
    assert notebook.revise_codex(doc, "people", "bram holt", "- Bram Holt: Alive; rescued by Rowan.")
    assert entry(doc, "people", "Bram Holt") == "Alive; rescued by Rowan.\n  - Told by Marta, Day 1: Bram died."
    assert notebook.revise_codex(doc, "people", "Bram Holt", "Alive.\n- Found him, Day 2: Alive in a cage.")
    assert entry(doc, "people", "Bram Holt") == "Alive.\n  - Found him, Day 2: Alive in a cage."
    assert not notebook.revise_codex(doc, "people", "Nobody", "x")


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
                       "summary": "Young shepherd who vanished from the south pasture; the village says goblins took her.",
                       "learned": "The village says goblins took her.",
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
    assert "\n  - Told by Marta Quell, Day 1: The village says goblins took her." in c["codex"]
    assert c["codex_through"] == dm["id"] and c["notebook_through"] == dm["id"]
    assert "Current codex (Rowan Hale's knowledge, latest facts only):" in calls[0][-1]["content"]

    engine.rewind(cid, dm["id"])
    c = db.get_campaign(cid)
    assert "Lissa Fenn" not in c["codex"] and "sniffed the lamp oil" not in c["notebook"]


def test_codex_only_change_leaves_notebook_alone(campaign, monkeypatch):
    async def chat(settings, messages, temperature=None, schema=None):
        return json.dumps({"time": "", "upserts": [], "removals": [], "codex": [
            {"section": "creatures", "name": "Shambling grave-corpse",
             "summary": "Slow, reeks of the grave, kept coming after a sword cut.", "learned": "",
             "source": "Fought one, Day 1"}]})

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
