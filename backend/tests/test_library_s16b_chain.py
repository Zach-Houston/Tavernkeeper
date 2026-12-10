"""The bridge into the next adventure carries a names-bearing recap of the story that just ended (the campaign's own
record, never book text) and tells the DM to close the old story by name and arrive in the new one by name."""

from app import adventure_chain as chain, db
from tests.test_library_chain import card, choose, client, dm, events, finish, last_user, offers, root, start  # noqa: F401


def test_library_chain_the_bridge_carries_a_recap_of_the_old_story_from_the_campaign_record(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    crown = card(offers(client, c["id"]), "adventure", "Hollow Crown Reach")
    dm.script.append("A courier rides in.")
    events(choose(client, c["id"], crown["id"]))
    text = last_user(dm.sent[-1])
    assert "Recap of the story that just ended (the campaign's own record)" in text
    assert "the village cheers" in text.lower()                              # the end of the last narration
    assert "Open the bridge by closing the story that just ended" in text
    assert "naming its first place or person from the opening passage" in text


def test_library_chain_the_recap_is_built_from_the_campaigns_own_text_only(client, dm):
    c = start(client)
    camp = db.get_campaign(c["id"])
    hist = [{"role": "dm", "content": "The old mill burns. [[spawn wolf]] " + "x " * 400 + "Ashes fall on Marta.", "data": {}}]
    recap = chain.old_story_recap(camp, hist)
    assert recap.endswith("Ashes fall on Marta.") and "[[" not in recap and len(recap) < 700
    assert "the story ended" not in chain.old_story_recap(camp, [])


def test_library_chain_a_road_bridge_still_closes_the_old_story_but_names_no_new_opening(client, dm):
    c = start(client)
    finish(client, dm, c["id"], level=3)
    road = card(offers(client, c["id"]), "road")
    dm.script.append("The road goes on.")
    events(choose(client, c["id"], road["id"]))
    text = last_user(dm.sent[-1])
    assert "Open the bridge by closing the story that just ended" in text
    assert "opening passage below" not in text


def test_library_chain_the_recap_is_strictly_bounded_whatever_the_notebook_holds():
    big = "Z" * 5000
    camp = {"atlas": f"Location: {big}\nPresent: {big}; {big}; {big}; {big}\n",
            "notebook": f"## NPC minds\n- {big}: {big}\n## Threads\n- {big}: {big}\n"}
    hist = [{"role": "dm", "content": "End. " * 400, "data": {}}]
    recap = chain.old_story_recap(camp, hist)
    assert 0 < len(recap) <= chain.RECAP_TOTAL_CHARS
