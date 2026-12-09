"""The layout in storage: the map endpoints, rollback with Rewind and Regenerate, old campaigns, the DM's view."""

import copy

from app import db, maps, prompts

from tests.test_api import client, events, fake_dm, new_campaign  # noqa: F401  (fixtures)
from tests.test_map_layout import tavern


def put(client, cid, layout):
    return client.put(f"/api/campaigns/{cid}/map", json=layout)


def hero_name(c) -> str:
    return c["character"]["name"]


def layout_for(c) -> dict:
    layout = tavern()
    layout["tokens"][0].update(name=hero_name(c))
    return layout


def test_map_old_campaign_has_empty_layout(client):
    c = new_campaign(client)
    assert c["layout"] == maps.empty()
    body = client.get(f"/api/campaigns/{c['id']}/map").json()
    assert body["areas"] == [] and body["tokens"] == [] and body["distances"] == {} and body["hero"] is None
    assert body["grid_max"] == 40 and body["feet_per_square"] == 5


def test_map_get_returns_layout_and_hero_distances(client):
    c = new_campaign(client)
    assert put(client, c["id"], layout_for(c)).status_code == 200
    body = client.get(f"/api/campaigns/{c['id']}/map").json()
    assert body["hero"] == "rowan" and body["distances"] == {"goblin-1": 15}
    assert [a["id"] for a in body["areas"]] == ["common-room", "kitchen"]
    assert body["exits"][1]["to"] == "kitchen"
    # the campaign payload the UI re-fetches after each turn carries it too
    assert client.get(f"/api/campaigns/{c['id']}").json()["layout"]["tokens"][1]["id"] == "goblin-1"
    assert client.get("/api/campaigns/9999/map").status_code == 404


def test_map_put_refuses_bad_layouts_and_changes_nothing(client):
    c = new_campaign(client)
    good = layout_for(c)
    put(client, c["id"], good)
    bad = copy.deepcopy(good)
    bad["tokens"][1].update(x=3, y=4)  # on top of the hero
    r = put(client, c["id"], bad)
    assert r.status_code == 422 and "already taken" in r.json()["detail"]["errors"][0]
    for junk in ({"areas": "no"}, {"areas": [1]}, {"areas": [{"id": 5}]}):
        assert put(client, c["id"], junk).status_code == 422
    assert client.get(f"/api/campaigns/{c['id']}/map").json()["tokens"][1]["x"] == 6


def test_map_hand_edit_is_undone_by_rewind(client, fake_dm):
    script, _ = fake_dm
    c = new_campaign(client)
    cid = c["id"]
    script += ["The door creaks."]
    events(client.post(f"/api/campaigns/{cid}/turn", json={"text": "I look around"}))
    msgs = client.get(f"/api/campaigns/{cid}/messages").json()
    put(client, cid, layout_for(c))  # recorded against the latest message
    assert len(client.get(f"/api/campaigns/{cid}/map").json()["areas"]) == 2
    client.delete(f"/api/campaigns/{cid}/messages/{msgs[-1]['id']}")
    assert client.get(f"/api/campaigns/{cid}/map").json()["areas"] == []
    assert db.get_campaign(cid)["layout"] == maps.empty()


def test_map_earlier_layout_survives_rewind_of_later_turns(client, fake_dm):
    script, _ = fake_dm
    c = new_campaign(client)
    cid = c["id"]
    script += ["First.", "Second."]
    events(client.post(f"/api/campaigns/{cid}/turn", json={"text": "one"}))
    put(client, cid, layout_for(c))
    events(client.post(f"/api/campaigns/{cid}/turn", json={"text": "two"}))
    moved = layout_for(c)
    moved["tokens"][1].update(x=7)
    put(client, cid, moved)
    assert client.get(f"/api/campaigns/{cid}/map").json()["tokens"][1]["x"] == 7
    msgs = client.get(f"/api/campaigns/{cid}/messages").json()
    second_player = next(m for m in msgs if m["content"] == "two")
    client.delete(f"/api/campaigns/{cid}/messages/{second_player['id']}")
    assert client.get(f"/api/campaigns/{cid}/map").json()["tokens"][1]["x"] == 6  # back to the first edit


def test_map_regenerate_rolls_back_the_dm_turns_layout(client, fake_dm):
    script, _ = fake_dm
    c = new_campaign(client)
    cid = c["id"]
    script += ["First take.", "Second take."]
    events(client.post(f"/api/campaigns/{cid}/turn", json={"text": "Hello"}))
    put(client, cid, layout_for(c))
    assert client.get(f"/api/campaigns/{cid}/map").json()["areas"]
    events(client.post(f"/api/campaigns/{cid}/regenerate"))
    assert client.get(f"/api/campaigns/{cid}/map").json()["areas"] == []


def test_map_reaches_the_dm_snapshot_only_when_there_is_one(client):
    c = new_campaign(client)
    cid = c["id"]
    state = prompts.current_state(db.get_campaign(cid), [])
    assert state["map"] == ""
    assert not any(name == "Map" for name, _ in prompts.snapshot_sections(db.get_campaign(cid), state, [], []))
    put(client, cid, layout_for(c))
    campaign = db.get_campaign(cid)
    state = prompts.current_state(campaign, [])
    sections = dict(prompts.snapshot_sections(campaign, state, [], []))
    assert "Goblin 1 (monster) at 6,4, 15 ft from" in sections["Map"]
    old = {**state, "map": ""}
    assert "Goblin 1" in prompts.state_delta(campaign, old, state, [])
    assert "Map" not in prompts.state_delta(campaign, state, state, [])
