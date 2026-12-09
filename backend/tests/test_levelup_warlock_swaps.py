"""Warlock level-up swaps (SRD 5.1): one known invocation for another legal one, and one known warlock spell for
another (plus an optional, labelled cantrip swap that goes beyond SRD 5.1). Both optional and skippable,
validated like every level-up choice, offered on a DM-granted level too."""

from __future__ import annotations

import pytest

from app import levelup, state
from app.character import Character

from .levelup_support import hero, legal, level_to
from .test_api import client, events, fake_dm, new_campaign  # noqa: F401  (fixtures)
from .test_levelup_api import _campaign_with, _char


def _inv_names(c: Character) -> list[str]:
    return [levelup._tail_name(x) for x in levelup._feature_lines(c, "Invocation")]


def _spell_names(c: Character) -> set[str]:
    return {s["name"] for s in levelup._sheet_spells(c)}


@pytest.fixture
def lock4() -> Character:
    return level_to(hero("warlock"), 4)


def test_invocation_swap_offered_from_level_3_when_the_warlock_knows_one():
    w2 = level_to(hero("warlock"), 2)
    assert _inv_names(w2)
    assert "invocation_swap" not in levelup.plan(hero("warlock"))["choices"]  # level 2 gains the first ones: nothing to swap
    for target in (3, 4, 6, 8):
        w = level_to(hero("warlock"), target - 1)
        spec = levelup.plan(w)["choices"]["invocation_swap"]
        assert spec["required"] is False and spec["count"] == 1
        assert {o["value"] for o in spec["drop"]} == set(_inv_names(w))
        assert not {o["value"] for o in spec["learn"]} & set(_inv_names(w))


def test_invocation_swap_not_offered_to_other_classes():
    for cls in ("wizard", "bard", "sorcerer", "cleric", "fighter"):
        assert "invocation_swap" not in levelup.plan(level_to(hero(cls), 3))["choices"]


def test_invocation_swap_is_applied_and_the_old_line_is_gone(lock4):
    spec = levelup.plan(lock4)["choices"]["invocation_swap"]
    drop, learn = spec["drop"][0]["value"], spec["learn"][-1]["value"]
    base = legal(levelup.plan(lock4))
    new, notes = levelup.apply(lock4, {**base, "invocation_swap": {"drop": drop, "learn": learn}})
    names = _inv_names(new)
    assert learn in names and drop not in names
    assert len(names) == len(_inv_names(lock4)) + len(base.get("invocations", []))
    assert "replaces " + drop in " ".join(notes)


def test_invocation_swap_may_be_skipped(lock4):
    new, _ = levelup.apply(lock4, legal(levelup.plan(lock4)))
    assert _inv_names(new)[: len(_inv_names(lock4))] == _inv_names(lock4)


def _refused(c, choice, text, **kw):
    with pytest.raises(levelup.LevelUpError, match=text):
        levelup.apply(c, {**legal(levelup.plan(c), **kw), "invocation_swap": choice})


def test_invocation_swap_illegal_choices_are_refused_and_change_nothing(lock4):
    spec = levelup.plan(lock4)["choices"]["invocation_swap"]
    known = _inv_names(lock4)
    learn = spec["learn"][0]["value"]
    snapshot = lock4.dump()
    _refused(lock4, {"drop": "Not An Invocation", "learn": learn}, "isn't an invocation you know")
    _refused(lock4, {"drop": known[0], "learn": "Totally Made Up"}, "not an Eldritch Invocation")
    _refused(lock4, {"drop": known[0], "learn": known[0]}, "already know")  # the same invocation
    _refused(lock4, {"drop": known[0], "learn": known[1]}, "already know")
    _refused(lock4, {"drop": known[0]}, "give")
    # level 9 invocation, prerequisite level not met
    _refused(lock4, {"drop": known[0], "learn": "Ascendant Step"}, "isn't available")
    # a pact-bound invocation of another pact
    other = "Pact of the Tome" if "Pact of the Blade" in " ".join(lock4.features) else "Pact of the Blade"
    wrong = "Book of Ancient Secrets" if other == "Pact of the Tome" else "Thirsting Blade"
    _refused(lock4, {"drop": known[0], "learn": wrong}, "isn't available")
    assert lock4.dump() == snapshot


def test_invocation_swap_cantrip_prerequisite_is_respected():
    w = level_to(hero("warlock"), 3)
    for inv in ("Agonizing Blast", "Eldritch Spear", "Repelling Blast"):
        w.features = [f for f in w.features if inv not in f]
    w.spells = [s for s in w.spells if not s.lower().startswith("eldritch blast")]
    plan = levelup.plan(w)
    spec = plan["choices"]["invocation_swap"]
    assert "Eldritch Spear" not in {o["value"] for o in spec["learn"]}
    other = next(o["value"] for o in plan["choices"]["cantrips"]["options"] if o["value"] != "eldritch-blast")
    base = {**legal(plan), "cantrips": [other]}
    with pytest.raises(levelup.LevelUpError, match="isn't available"):
        levelup.apply(w, {**base, "invocation_swap": {"drop": spec["drop"][0]["value"], "learn": "Eldritch Spear"}})
    # taking Eldritch Blast this very level makes the invocation legal
    base["cantrips"] = ["eldritch-blast"]
    new, _ = levelup.apply(w, {**base, "invocation_swap": {"drop": spec["drop"][0]["value"], "learn": "Eldritch Spear"}})
    assert "Eldritch Spear" in _inv_names(new)


def test_invocation_swap_cannot_take_an_invocation_also_picked_as_new():
    w = level_to(hero("warlock"), 4)  # level 5 gains one more invocation
    plan = levelup.plan(w)
    assert "invocations" in plan["choices"]
    new_pick = plan["choices"]["invocations"]["options"][0]["value"]
    base = {**legal(plan), "invocations": [new_pick]}
    drop = plan["choices"]["invocation_swap"]["drop"][0]["value"]
    with pytest.raises(levelup.LevelUpError, match="isn't available"):
        levelup.apply(w, {**base, "invocation_swap": {"drop": drop, "learn": new_pick}})


def test_invocation_swap_picks_an_invocation_the_new_pact_allows():
    w = level_to(hero("warlock"), 2)  # level 3 chooses the pact boon
    plan = levelup.plan(w)
    boon = plan["choices"]["pact_boon"]["options"][0]["value"]
    spec = plan["choices"].get("invocation_swap")
    assert spec is None or all(o["value"] != "Book of Ancient Secrets" for o in spec["learn"]) or boon == "Pact of the Tome"
    tome = {**legal(plan), "pact_boon": ["Pact of the Tome"]}
    drop = _inv_names(w)[0]
    new, _ = levelup.apply(w, {**tome, "invocation_swap": {"drop": drop, "learn": "Book of Ancient Secrets"}})
    assert "Book of Ancient Secrets" in _inv_names(new) and drop not in _inv_names(new)


# --- the spell swap (SRD 5.1: a known warlock spell, not a cantrip) --------------------------------

def test_warlock_spell_swap_is_offered_and_applied(lock4):
    spec = levelup.plan(lock4)["choices"]["swap"]
    assert spec["required"] is False
    assert all(o["level"] >= 1 for o in spec["drop"])  # no cantrip can be dropped
    drop, learn = spec["drop"][0], spec["learn"][-1]["value"]
    new, _ = levelup.apply(lock4, {**legal(levelup.plan(lock4)), "swap": {"drop": drop["value"], "learn": learn}})
    assert drop["label"] not in _spell_names(new) and spec["learn"][-1]["label"] in _spell_names(new)


def test_warlock_spell_swap_still_refuses_a_cantrip_as_the_spell(lock4):
    spec = levelup.plan(lock4)["choices"]["swap"]
    cantrip = next(s["key"] for s in levelup._sheet_spells(lock4) if s["level"] == 0)
    with pytest.raises(levelup.LevelUpError, match="isn't a spell you know"):
        levelup.apply(lock4, {**legal(levelup.plan(lock4)), "swap": {"drop": cantrip, "learn": spec["learn"][0]["value"]}})


# --- the optional cantrip swap (beyond SRD 5.1) ---------------------------------------------------------

def test_cantrip_swap_is_offered_labelled_and_optional(lock4):
    spec = levelup.plan(lock4)["choices"]["cantrip_swap"]
    assert spec["required"] is False and spec["count"] == 1 and spec["defer_open"] is True
    assert "beyond SRD 5.1" in spec["note"] and "DM may not use it" in spec["note"]
    known = _spell_names(lock4)
    assert spec["drop"] and all(o["label"] in known for o in spec["drop"])
    assert spec["learn"] and not {o["label"] for o in spec["learn"]} & known
    assert all(levelup._spell_map()[levelup._norm(o["value"])]["level"] == 0 for o in spec["learn"])
    assert "cantrip_swap" not in levelup.plan(level_to(hero("wizard"), 3))["choices"]
    new, _ = levelup.apply(lock4, legal(levelup.plan(lock4)))  # skipping it changes nothing
    assert {o["label"] for o in spec["drop"]} <= _spell_names(new)


def test_eldritch_blast_cannot_be_dropped_while_an_invocation_needs_it():
    w = level_to(hero("warlock"), 3)
    w.features.append("Invocation: Agonizing Blast: add Charisma to Eldritch Blast damage.")
    spec = levelup.plan(w)["choices"]["cantrip_swap"]
    assert "eldritchblast" not in {o["value"] for o in spec["drop"]}
    with pytest.raises(levelup.LevelUpError, match="needs it"):
        levelup.apply(w, {**legal(levelup.plan(w)), "cantrip_swap": {"drop": "eldritchblast", "learn": spec["learn"][0]["value"]}})


def test_cantrip_swap_is_applied_with_its_attack_row(lock4):
    spec = levelup.plan(lock4)["choices"]["cantrip_swap"]
    drop = spec["drop"][0]
    learn = next((o for o in spec["learn"] if levelup._spell_map()[levelup._norm(o["value"])].get("attack")), spec["learn"][-1])
    new, notes = levelup.apply(lock4, {**legal(levelup.plan(lock4)), "cantrip_swap": {"drop": drop["value"], "learn": learn["value"]}})
    names = _spell_names(new)
    assert drop["label"] not in names and learn["label"] in names
    assert drop["label"] not in {a.name for a in new.attacks}
    assert "replaces " + drop["value"] in " ".join(notes)
    if levelup._spell_map()[levelup._norm(learn["value"])].get("attack"):
        row = next(a for a in new.attacks if a.name == learn["label"])
        assert row.to_hit == levelup.proficiency_bonus(new.level) + levelup._mod(new, "charisma")


def test_cantrip_swap_refused_cases(lock4):
    plan = levelup.plan(lock4)
    spec = plan["choices"]["cantrip_swap"]
    drop, learn = spec["drop"][0]["value"], spec["learn"][0]["value"]
    base = legal(plan)

    def refused(swap, match):
        with pytest.raises(levelup.LevelUpError, match=match):
            levelup.apply(lock4, {**base, "cantrip_swap": swap})
    refused({"drop": "Nonsense Spell", "learn": learn}, "not an SRD spell")
    refused({"drop": "Vicious Mockery", "learn": learn}, "isn't a cantrip you know")
    refused({"drop": "Fireball", "learn": learn}, "isn't a cantrip you know")
    refused({"drop": drop, "learn": drop}, "already known|same cantrip")  # same cantrip
    refused({"drop": drop, "learn": "Nonsense Spell"}, "not an SRD spell")
    refused({"drop": drop, "learn": "Fireball"}, "isn't a cantrip")
    refused({"drop": drop, "learn": "Vicious Mockery"}, "not on the warlock spell list")  # a bard cantrip
    refused({"drop": drop}, "give")
    for other in spec["drop"][1:2]:  # a cantrip already known
        refused({"drop": drop, "learn": other["value"]}, "already known")
    assert lock4.level == 4


def test_cantrip_swap_kept_open_on_a_dm_granted_level_and_resolved(lock4):
    c, _ = state.apply_tags("[[level up]]", lock4)
    assert "cantrip_swap" in c.pending_levelup[0]["open"]
    view = levelup._pending_view(c)[0]["choices"]["cantrip_swap"]
    drop, learn = view["drop"][0]["value"], view["learn"][-1]
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(c, {"cantrip_swap": {"drop": drop, "learn": drop}})
    new, _ = levelup.resolve(c, {"cantrip_swap": {"drop": drop, "learn": learn["value"]}})
    assert learn["label"] in _spell_names(new)
    kept, _ = levelup.resolve(c, {"cantrip_swap": "keep"})
    assert not kept.pending_levelup or "cantrip_swap" not in kept.pending_levelup[0]["open"]


def test_resolve_with_only_optional_swaps_open_finishes_in_one_empty_apply(lock4):
    c, _ = state.apply_tags("[[level up]]", lock4)
    picks = {k: v for k, v in legal(levelup.plan(lock4)).items() if k in c.pending_levelup[0]["open"] or k == "hp"}
    c, _ = levelup.resolve(c, picks)
    assert set(c.pending_levelup[0]["open"]) <= set(levelup.SWAP_KINDS)
    new, notes = levelup.resolve(c, {})
    assert not new.pending_levelup
    assert new.spells == c.spells and _inv_names(new) == _inv_names(c)
    assert "Kept as they are" in " ".join(notes)


def test_apply_with_only_optional_swaps_untouched_levels_up_in_one_click(client, fake_dm):
    w = level_to(hero("warlock"), 4)
    c = _campaign_with(client, w)
    got = client.get(f"/api/campaigns/{c['id']}/level-up").json()
    assert {"swap", "cantrip_swap", "invocation_swap"} <= set(got["plan"]["choices"])
    assert "beyond SRD 5.1" in got["plan"]["choices"]["cantrip_swap"]["note"]
    ok = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": legal(levelup.plan(w))}).json()
    assert ok["ok"] is True and _char(client, c["id"]).level == 5


def test_api_cantrip_swap_post_and_resolve(client, fake_dm):
    script, _ = fake_dm
    w = level_to(hero("warlock"), 4)
    c = _campaign_with(client, w)
    spec = client.get(f"/api/campaigns/{c['id']}/level-up").json()["plan"]["choices"]["cantrip_swap"]
    drop, learn = spec["drop"][0], spec["learn"][-1]
    base = legal(levelup.plan(w))
    bad = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": {**base, "cantrip_swap": {"drop": drop["value"], "learn": drop["value"]}}}).json()
    assert bad["ok"] is False and _char(client, c["id"]).level == 4
    ok = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": {**base, "cantrip_swap": {"drop": drop["value"], "learn": learn["value"]}}}).json()
    assert ok["ok"] is True
    assert learn["label"] in _spell_names(_char(client, c["id"]))
    c2 = _campaign_with(client, level_to(hero("warlock"), 4))  # a DM-granted level
    script.append("The patron stirs. [[level up]]")
    events(client.post(f"/api/campaigns/{c2['id']}/turn", json={"text": "I pray."}))
    pending = client.get(f"/api/campaigns/{c2['id']}/level-up").json()["pending"]
    pspec = pending[0]["choices"]["cantrip_swap"]
    url = f"/api/campaigns/{c2['id']}/level-up/resolve"
    ok = client.post(url, json={"choices": {"cantrip_swap": {"drop": pspec["drop"][0]["value"], "learn": pspec["learn"][-1]["value"]}}}).json()
    assert ok["ok"] is True and pspec["learn"][-1]["label"] in _spell_names(_char(client, c2["id"]))
    others = {k: v for k, v in legal(levelup.plan(level_to(hero("warlock"), 4))).items() if k != "hp" and k in pending[0]["choices"]}
    assert client.post(url, json={"choices": {**others, "hp": "average"}}).json()["ok"] is True
    done = client.post(url, json={"choices": {}}).json()  # the remaining swaps close with one empty apply
    assert done["ok"] is True
    assert not client.get(f"/api/campaigns/{c2['id']}/level-up").json()["pending"]


def test_warlock_spell_swap_to_a_spell_level_without_slots_is_refused(lock4):
    spec = levelup.plan(lock4)["choices"]["swap"]
    drop = spec["drop"][0]["value"]
    with pytest.raises(levelup.LevelUpError, match="up to level"):
        levelup.apply(lock4, {**legal(levelup.plan(lock4)), "swap": {"drop": drop, "learn": "wish"}})


# --- the DM-granted level path ---------------------------------------------------------------------

def test_dm_granted_level_keeps_the_swaps_open_and_resolve_applies_them(lock4):
    c, _ = state.apply_tags("[[level up]]", lock4)
    entry = c.pending_levelup[0]
    assert {"invocation_swap", "swap"} <= set(entry["open"])
    view = levelup._pending_view(c)[0]["choices"]
    assert {"invocation_swap", "swap"} <= set(view)
    drop = view["invocation_swap"]["drop"][0]["value"]
    learn = view["invocation_swap"]["learn"][-1]["value"]
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(c, {"invocation_swap": {"drop": drop, "learn": drop}})
    new, _ = levelup.resolve(c, {"invocation_swap": {"drop": drop, "learn": learn}})
    assert learn in _inv_names(new) and drop not in _inv_names(new)
    assert not new.pending_levelup or "invocation_swap" not in new.pending_levelup[0]["open"]


def test_dm_granted_level_swaps_can_be_kept_as_they_are(lock4):
    c, _ = state.apply_tags("[[level up]]", lock4)
    open_ = set(c.pending_levelup[0]["open"])
    new, notes = levelup.resolve(c, {"invocation_swap": "keep", "swap": "keep"})
    assert _inv_names(new) == _inv_names(c)
    left = set(new.pending_levelup[0]["open"]) if new.pending_levelup else set()
    assert not left & {"invocation_swap", "swap"} and open_ & {"invocation_swap", "swap"}
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(c, {"asi": "keep"})


def test_keeping_a_choice_that_is_no_longer_open_says_so(lock4):
    c, _ = state.apply_tags("[[level up]]", lock4)
    new, _ = levelup.resolve(c, {"swap": "keep"})
    assert new.pending_levelup  # the invocation swap is still open
    with pytest.raises(levelup.LevelUpError, match="isn't open"):
        levelup.resolve(new, {"swap": "keep"})


# --- the API -------------------------------------------------------------------------------------------

def test_api_get_offers_the_swap_and_post_applies_or_refuses_it(client, fake_dm):
    w = level_to(hero("warlock"), 4)
    c = _campaign_with(client, w)
    got = client.get(f"/api/campaigns/{c['id']}/level-up").json()
    spec = got["plan"]["choices"]["invocation_swap"]
    drop, learn = spec["drop"][0]["value"], spec["learn"][-1]["value"]
    base = legal(levelup.plan(w))
    bad = client.post(f"/api/campaigns/{c['id']}/level-up",
                      json={"choices": {**base, "invocation_swap": {"drop": "Nope", "learn": learn}}}).json()
    assert bad["ok"] is False and "invocation" in bad["text"]
    assert _char(client, c["id"]).level == 5 - 1  # nothing changed
    ok = client.post(f"/api/campaigns/{c['id']}/level-up", json={"choices": {**base, "invocation_swap": {"drop": drop, "learn": learn}}}).json()
    assert ok["ok"] is True
    names = _inv_names(_char(client, c["id"]))
    assert learn in names and drop not in names


def test_api_resolve_applies_the_swap_of_a_dm_granted_level(client, fake_dm):
    script, _ = fake_dm
    c = _campaign_with(client, level_to(hero("warlock"), 4))
    script.append("The patron stirs. [[level up]]")
    events(client.post(f"/api/campaigns/{c['id']}/turn", json={"text": "I pray."}))
    pending = client.get(f"/api/campaigns/{c['id']}/level-up").json()["pending"]
    spec = pending[0]["choices"]["invocation_swap"]
    drop, learn = spec["drop"][0]["value"], spec["learn"][-1]["value"]
    url = f"/api/campaigns/{c['id']}/level-up/resolve"
    bad = client.post(url, json={"choices": {"invocation_swap": {"drop": drop, "learn": drop}}}).json()
    assert bad["ok"] is False
    ok = client.post(url, json={"choices": {"invocation_swap": {"drop": drop, "learn": learn}}}).json()
    assert ok["ok"] is True and learn in _inv_names(_char(client, c["id"]))
