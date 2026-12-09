"""The change stamp the UI polls so it can refresh after a change made outside the app."""

import sqlite3

from tests.test_api import client, new_campaign  # noqa: F401  (fixtures)
from tests.test_map_api import layout_for, put


def rev(client, cid) -> str:
    r = client.get(f"/api/campaigns/{cid}/revision")
    assert r.status_code == 200
    return r.json()["revision"]


def test_revision_is_stable_when_nothing_changes(client):
    c = new_campaign(client)
    first = rev(client, c["id"])
    client.get(f"/api/campaigns/{c['id']}")
    client.get(f"/api/campaigns/{c['id']}/map")
    client.get(f"/api/campaigns/{c['id']}/messages")
    client.get("/api/campaigns")
    assert rev(client, c["id"]) == first
    assert client.get("/api/campaigns/9999/revision").status_code == 404


def test_revision_changes_with_the_character(client):
    c = new_campaign(client)
    before = rev(client, c["id"])
    ch = dict(c["character"], hp=c["character"]["hp"] - 1)
    assert client.patch(f"/api/campaigns/{c['id']}", json={"character": ch}).status_code == 200
    after = rev(client, c["id"])
    assert after != before
    assert rev(client, c["id"]) == after


def test_revision_changes_with_the_layout(client):
    c = new_campaign(client)
    before = rev(client, c["id"])
    assert put(client, c["id"], layout_for(c)).status_code == 200
    placed = rev(client, c["id"])
    assert placed != before
    moved = layout_for(c)
    moved["tokens"][1]["x"] = 7
    assert put(client, c["id"], moved).status_code == 200
    assert rev(client, c["id"]) not in (before, placed)


def test_revision_changes_with_the_messages(client):
    c = new_campaign(client)
    before = rev(client, c["id"])
    assert client.post(f"/api/campaigns/{c['id']}/roll", json={"expression": "1d20"}).status_code == 200
    assert rev(client, c["id"]) != before


def test_revision_sees_a_database_edit_made_outside_the_app(client, tmp_path):
    c = new_campaign(client)
    before = rev(client, c["id"])
    conn = sqlite3.connect(tmp_path / "test.sqlite3")
    conn.execute("UPDATE campaigns SET name = name || '!' WHERE id = ?", (c["id"],))
    conn.commit()
    conn.close()
    assert rev(client, c["id"]) != before


def test_revision_is_per_campaign(client):
    a, b = new_campaign(client), new_campaign(client)
    before = rev(client, b["id"])
    client.post(f"/api/campaigns/{a['id']}/roll", json={"expression": "1d6"})
    assert rev(client, b["id"]) == before


def test_revision_reads_ids_not_content_and_still_sees_an_in_place_snapshot_edit(client):
    from app import db
    c = new_campaign(client)
    cid = c["id"]
    db.add_snapshot("notebooks", cid, 0, "one")
    before = rev(client, cid)
    assert rev(client, cid) == before
    db.set_snapshot_text("notebooks", cid, "two")  # an edit in place (same length): still moves the stamp
    assert rev(client, cid) != before
