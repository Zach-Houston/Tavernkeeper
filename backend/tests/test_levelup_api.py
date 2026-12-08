"""The level-up API: plan, apply, refusals, resolve, and that Rewind and Regenerate undo a level-up and the DM hears it."""

from __future__ import annotations

import pytest

from app import db, levelup
from app.character import Character

from .levelup_support import hero, legal, level_to
from .test_api import client, events, fake_dm, new_campaign  # noqa: F401  (fixtures)


def _campaign_with(client, character: Character) -> dict:
    c = new_campaign(client, "blank")
    client.patch(f"/api/campaigns/{c['id']}", json={"character": character.dump()})
    return c


def _char(client, cid: int) -> Character:
    return Character.model_validate(client.get(f"/api/campaigns/{cid}").json()["character"])


def _messages(client, cid: int) -> list[dict]:
    return client.get(f"/api/campaigns/{cid}/messages").json()


def test_levelup_api_get_returns_the_plan_pending_levels_and_xp(client):
    c = _campaign_with(client, level_to(hero("wizard"), 3))
    got = client.get(f"/api/campaigns/{c['id']}/level-up").json()
    assert got["level"] == 3 and got["xp"] == 0 and got["xp_needed"] == 2700 and got["xp_reached"] is False
    assert got["pending"] == [] and got["plan"]["level"] == 4 and "asi" in got["plan"]["choices"]
    assert got["plan"]["hp"]["gain_average"] == 3 + 1 + 2 and got["plan"]["proficiency_bonus"] == {"before": 2, "after": 2}
    assert client.get("/api/campaigns/999/level-up").status_code == 404
    top = _campaign_with(client, level_to(hero("fighter"), 20))
    got = client.get(f"/api/campaigns/{top['id']}/level-up").json()
    assert got["plan"] is None and got["xp_needed"] is None


def test_levelup_api_apply_levels_up_records_a_sheet_line_and_tells_the_dm(client, fake_dm):
    script, sent = fake_dm
    before = level_to(hero("wizard"), 3)
    c = _campaign_with(client, before)
    choices = legal(levelup.plan(before), asi={"intelligence": 2})
    out = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": choices}).json()
    assert out["ok"] is True and out["character"]["level"] == 4 and out["character"]["abilities"]["intelligence"] == before.abilities["intelligence"] + 2
    msg = out["message"]
    assert msg["role"] == "roll" and msg["data"]["kind"] == "sheet" and msg["data"]["by"] == "player"
    assert "reaches level 4" in msg["content"] and "Ability Score Improvement" in msg["content"] and "average" in msg["content"]
    assert msg["data"]["state_before"]["level"] == 3
    assert "narrate this level-up exactly as listed" in msg["data"]["summary"]
    stored = _char(client, c["id"])
    assert stored.level == 4 and stored.pending_levelup == []
    assert len([s for s in stored.spells if "in spellbook" in s]) == 12  # 6 + 2 per level gained: levels 2, 3 and 4
    # the DM is told on its next turn, in the story, exactly what was gained
    script.append("The magic settles into you.")
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I study my notes."}))
    sent_text = "\n".join(m["content"] for m in sent[-1])
    assert "[Sheet] Test reaches level 4" in sent_text and "narrate this level-up exactly as listed" in sent_text
    assert "level 4 Human Wizard" in sent_text  # the new sheet reached the DM too


def test_levelup_api_refusal_reports_why_and_records_nothing(client):
    before = level_to(hero("wizard"), 3)
    c = _campaign_with(client, before)
    good = legal(levelup.plan(before))
    for bad, why in (({**good, "asi": {"intelligence": 1}}, "choose"), ({**good, "spells": ["fireball", "shield"]}, "up to level"),
                     ({"hp": "average"}, "required"), ({**good, "hp": "lots"}, "average")):
        out = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": bad}).json()
        assert out["ok"] is False and why in out["text"] and out["message"] is None
        assert out["character"]["level"] == 3
    assert _messages(client, c["id"]) == [] and _char(client, c["id"]).dump() == before.dump()
    assert client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": {}}).json()["ok"] is False  # level 3 -> 4 needs the ASI
    twenty = _campaign_with(client, level_to(hero("fighter"), 20))
    out = client.post(f"/api/campaigns/{twenty['id']}/level-up", json={"choices": {}}).json()
    assert out["ok"] is False and "level 20" in out["text"]
    assert client.post(f"/api/campaigns/{c['id']}/level-up/resolve", json={"choices": {"hp": "roll"}}).json()["ok"] is False


def test_levelup_api_rewind_undoes_a_level_up(client):
    before = level_to(hero("cleric"), 3)
    c = _campaign_with(client, before)
    first = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": legal(levelup.plan(before))}).json()
    assert first["ok"] and _char(client, c["id"]).level == 4
    mid = first["message"]["id"]
    second_in = _char(client, c["id"])
    second = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": legal(levelup.plan(second_in))}).json()
    assert second["ok"] and _char(client, c["id"]).level == 5
    client.delete(f"/api/campaigns/{c['id']}/messages/{second['message']['id']}")
    assert _char(client, c["id"]).dump() == second_in.dump()
    client.delete(f"/api/campaigns/{c['id']}/messages/{mid}")
    assert _char(client, c["id"]).dump() == before.dump()
    assert _messages(client, c["id"]) == []


def test_levelup_api_regenerate_undoes_a_level_up_the_dm_tag_made(client, fake_dm):
    script, _ = fake_dm
    before = level_to(hero("fighter"), 1)
    c = _campaign_with(client, before)
    script += ["You have learned much. [[level up]]", "You have learned little."]
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I train."}))
    leveled = _char(client, c["id"])
    assert leveled.level == 2 and leveled.pending_levelup  # the tag applied the level and left the roll open
    events(client.post(f"/api/campaigns/{c['id']}/regenerate"))
    again = _char(client, c["id"])
    assert again.level == 1 and again.pending_levelup == [] and again.dump() == before.dump()
    assert [m["content"] for m in _messages(client, c["id"])] == ["I train.", "You have learned little."]


def test_levelup_api_resolve_settles_what_the_dm_left_open_and_rewind_restores_it(client, fake_dm):
    script, _ = fake_dm
    start = level_to(hero("wizard"), 3)
    c = _campaign_with(client, start)
    script.append("A surge of insight. [[level up]]")
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I read."}))
    pending = client.get(f"/api/campaigns/{c['id']}/level-up").json()["pending"]
    assert [p["level"] for p in pending] == [4] and set(pending[0]["choices"]) == {"hp", "asi", "cantrips", "spells"}
    assert pending[0]["choices"]["hp"]["applied"] == pending[0]["hp_gain"]
    leveled = _char(client, c["id"])
    picks = {"hp": "roll", "asi": {"intelligence": 1, "wisdom": 1},
             "cantrips": [pending[0]["choices"]["cantrips"]["options"][0]["value"]],
             "spells": [o["value"] for o in pending[0]["choices"]["spells"]["options"][:2]]}
    out = client.post(f"/api/campaigns/{c['id']}/level-up/resolve", json={"choices": picks}).json()
    assert out["ok"] and out["character"]["pending_levelup"] == [] and "settles level-up choices" in out["text"]
    assert out["message"]["data"]["state_before"]["pending_levelup"]
    done = _char(client, c["id"])
    assert done.level == 4 and done.abilities["wisdom"] == leveled.abilities["wisdom"] + 1
    assert any("instead of the average" in x["text"] for x in out["message"]["data"]["changes"])
    assert client.get(f"/api/campaigns/{c['id']}/level-up").json()["pending"] == []
    bad = client.post(f"/api/campaigns/{c['id']}/level-up/resolve", json={"choices": {"hp": "average"}}).json()
    assert bad["ok"] is False
    client.delete(f"/api/campaigns/{c['id']}/messages/{out['message']['id']}")
    assert _char(client, c["id"]).dump() == leveled.dump()


def test_levelup_api_refuses_while_the_dm_is_responding(client, monkeypatch):
    from app import engine
    c = _campaign_with(client, level_to(hero("wizard"), 3))
    lock = engine.lock_for(c["id"])

    async def hold():
        await lock.acquire()

    import asyncio
    asyncio.run(hold())
    try:
        assert client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": {}}).status_code == 409
    finally:
        lock.release()
