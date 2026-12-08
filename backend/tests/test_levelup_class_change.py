"""A hand-edited class or level: the sheet drops what no longer applies and gains what does."""

from __future__ import annotations

from app import levelup, progression
from app.character import Character, Resource

from .levelup_support import hero, level_to
from .test_api import client, new_campaign  # noqa: F401  (fixtures)


def _edit(c: Character, cls: str | None = None, level: int | None = None) -> tuple[Character, list[str]]:
    new = c.model_copy(deep=True)
    if cls:
        new.char_class = cls
    if level:
        new.level = level
    return new, levelup.change_class_or_level(new, c)


def _names(c: Character) -> set[str]:
    return {progression.feature_name(f) for f in c.features}


def _res(c: Character) -> dict[str, Resource]:
    return {r.name: r for r in c.resources}


def test_levelup_barbarian_to_wizard_drops_rage_and_unarmored_defense():
    b = hero("barbarian")
    assert "Rage" in _names(b) and "Rage" in _res(b)
    w, notes = _edit(b, "Wizard")
    names = _names(w)
    assert "Rage" not in names and "Unarmored Defense" not in names
    assert {"Arcane Recovery", "Spellcasting"} <= names
    assert "Rage" not in _res(w) and "Arcane Recovery" in _res(w)
    assert [(s.level, s.max, s.remaining) for s in w.spell_slots] == [(1, 2, 2)]
    assert w.hit_dice == "1d6"
    assert "Feature removed: Rage" in notes and "Resource removed: Rage" in notes and any(n.startswith("Spell slots") for n in notes)
    assert (w.max_hp, w.hp) == (b.max_hp, b.hp)  # HP stays as it was


def test_levelup_wizard_to_fighter_loses_slots_spells_and_arcane_recovery():
    w = hero("wizard")
    assert w.spells and w.spell_slots
    f, notes = _edit(w, "Fighter")
    names = _names(f)
    assert "Spellcasting" not in names and "Arcane Recovery" not in names
    assert "Second Wind" in names  # the Fighting Style is a choice the player makes, not added
    assert f.spell_slots == [] and not f.pact_magic
    assert f.spells == [] and not [a for a in f.attacks if "spell attack" in a.notes.lower()]
    assert {"Second Wind"} <= set(_res(f)) and "Arcane Recovery" not in _res(f)
    assert f.hit_dice == "1d10"
    assert any(n.startswith("Spells removed") for n in notes)


def test_levelup_cleric_5_to_warlock_5_gets_pact_slots_and_the_fiend():
    cl = level_to(hero("cleric"), 5)
    assert cl.subclass == "Life Domain"
    wl, _ = _edit(cl, "Warlock")
    assert wl.pact_magic and [(s.level, s.max) for s in wl.spell_slots] == [(3, 2)]
    assert "Fiend" in wl.subclass
    assert "Channel Divinity" not in _res(wl) and "Divine Domain" not in _names(wl)
    assert wl.hit_dice == "5d8"
    assert not wl.pending_levelup


def test_levelup_lowering_the_level_drops_scaled_features_and_the_subclass():
    r = level_to(hero("rogue"), 5)
    assert r.subclass and "Uncanny Dodge" in _names(r)
    low, _ = _edit(r, level=2)
    assert "Uncanny Dodge" not in _names(low) and low.subclass == ""
    sneak = next(f for f in low.features if progression.feature_name(f) == "Sneak Attack")
    assert "1d6" in sneak and "3d6" not in sneak
    assert low.hit_dice == "2d8"


def test_levelup_lowering_a_casters_level_lowers_slots_and_spells_above_reach():
    w = level_to(hero("wizard"), 5)
    assert any(s.level == 3 for s in w.spell_slots)
    low, _ = _edit(w, level=2)
    assert [(s.level, s.max) for s in low.spell_slots] == [(1, 3)]
    assert all(s.remaining <= s.max for s in low.spell_slots)
    assert "level 3" not in " ".join(low.spells).lower()


def test_levelup_racial_lines_hand_written_lines_and_hand_added_resources_survive():
    b = hero("barbarian", "half-elf")
    racial = [f for f in b.features if not progression.is_class_feature(progression.feature_name(f))]
    b.features.append("Family Heirloom: my grandfather's lucky coin")
    b.resources.append(Resource(name="Lucky Coin", max=1, remaining=1, recharge="long"))
    b.spells.append("Cosmic Whisper: a hand-written note")
    b.spells.append("Vicious Mockery (cantrip, racial): taunt")
    w, _ = _edit(b, "Wizard")
    assert all(line in w.features for line in racial)
    assert "Family Heirloom: my grandfather's lucky coin" in w.features
    assert "Lucky Coin" in _res(w) and "Rage" not in _res(w)
    assert "Cosmic Whisper: a hand-written note" in w.spells
    assert "Vicious Mockery (cantrip, racial): taunt" in w.spells


def test_levelup_a_class_change_clears_pending_choices():
    c = hero("fighter")
    c.pending_levelup = [{"level": 2, "open": {"hp": True}}]
    f, _ = _edit(c, "Rogue")
    assert f.pending_levelup == []


def test_levelup_the_new_class_subclass_arrives_at_its_level():
    f = level_to(hero("fighter"), 3)
    assert f.subclass == "Champion"
    cl, _ = _edit(f, "Paladin", 3)
    assert cl.subclass != "Champion" and cl.subclass
    assert "Divine Sense" in _res(cl) and "Second Wind" not in _res(cl)


def test_levelup_a_hand_edit_over_the_api_returns_notes_and_the_new_sheet(client):
    created = new_campaign(client, "blank")
    cid = created["id"]
    b = hero("barbarian")
    client.patch(f"/api/campaigns/{cid}", json={"character": b.dump()})
    edited = b.model_copy(deep=True)
    edited.char_class = "Wizard"
    resp = client.patch(f"/api/campaigns/{cid}", json={"character": edited.dump()})
    body = resp.json()
    assert resp.status_code == 200 and body["id"] == cid and "character" in body
    assert "Feature removed: Rage" in body["notes"]
    got = Character.model_validate(client.get(f"/api/campaigns/{cid}").json()["character"])
    assert "Rage" not in _names(got) and "Arcane Recovery" in _names(got) and got.spell_slots
    # no class/level change: no notes
    plain = client.patch(f"/api/campaigns/{cid}", json={"name": "Renamed"}).json()
    assert "notes" not in plain
