"""Level-up review fixes: resolve vs apply HP, overlapping spell kinds, HP floors, bad input, magic rows, Agonizing Blast."""

from __future__ import annotations

import random

import pytest

from app import levelup, state
from app.character import Attack, Character, ability_mod

from .levelup_support import hero, legal, level_to
from .test_api import client, fake_dm, new_campaign  # noqa: F401  (fixtures)
from .test_levelup_api import _campaign_with


def _with_con(c: Character, score: int) -> Character:
    d = c.dump()
    d["abilities"] = {**c.abilities, "constitution": score}
    return Character.model_validate(d)


@pytest.mark.parametrize("asi", [None, {"constitution": 2}, {"constitution": 1, "strength": 1}])
@pytest.mark.parametrize("con", [None, 14, 8])
def test_levelup_resolve_and_apply_give_the_same_max_hp_for_the_same_choices(asi, con):
    base = level_to(hero("fighter"), 3)
    if con:
        base = _with_con(base, con)  # a hand-edited CON: the sheet's max HP is not shifted by it
    choices = {"hp": "roll", **({"asi": asi} if asi else {"asi": {"strength": 2}})}
    direct, _ = levelup.apply(base, choices, random.Random(3))
    dm, _ = levelup.apply(base, {}, defer=True)
    done, _ = levelup.resolve(dm, choices, random.Random(3))
    assert done.max_hp == direct.max_hp and done.hp == direct.hp
    assert done.pending_levelup == []


def test_levelup_resolve_after_a_con_change_between_the_tag_and_the_roll_is_not_double_counted():
    base = level_to(hero("fighter"), 3)
    dm, _ = levelup.apply(base, {}, defer=True)
    edited = _with_con(dm, int(dm.abilities["constitution"]) + 2)  # hand edit: no HP shift
    done, _ = levelup.resolve(edited, {"hp": "roll", "asi": {"strength": 2}}, random.Random(3))
    direct, _ = levelup.apply(_with_con(base, int(base.abilities["constitution"]) + 2), {"hp": "roll", "asi": {"strength": 2}}, random.Random(3))
    assert done.max_hp == direct.max_hp


def test_levelup_a_con_asi_resolved_in_two_steps_keeps_the_pending_hp_gain_consistent():
    base = level_to(hero("fighter"), 3)
    dm, _ = levelup.apply(base, {}, defer=True)
    step, _ = levelup.resolve(dm, {"asi": {"constitution": 2}})
    entry = step.pending_levelup[0]
    assert set(entry["open"]) == {"hp"}
    d = ability_mod(step.abilities["constitution"]) - ability_mod(dm.abilities["constitution"])
    assert entry["hp_gain"] == dm.pending_levelup[0]["hp_gain"] + d
    done, _ = levelup.resolve(step, {"hp": "roll"}, random.Random(3))
    direct, _ = levelup.apply(base, {"hp": "roll", "asi": {"constitution": 2}}, random.Random(3))
    assert done.max_hp == direct.max_hp


def _bard_9():
    return level_to(hero("bard"), 9, asi="spread")


def _bard_5():  # level 6 brings spells known, a swap and Magical Secrets at once
    return level_to(hero("bard"), 5, asi="spread")


def _opts(plan, kind):
    return [o["value"] for o in plan["choices"][kind]["options"]]


def test_levelup_the_same_spell_through_swap_and_magical_secrets_is_refused():
    c = _bard_9()
    plan = levelup.plan(c)
    shared = next(o["value"] for o in plan["choices"]["swap"]["learn"] if o["value"] in _opts(plan, "magical_secrets"))
    other = next(v for v in _opts(plan, "magical_secrets") if v != shared)
    base = legal(plan, asi=None)
    drop = plan["choices"]["swap"]["drop"][0]["value"]
    snap = c.dump()
    with pytest.raises(levelup.LevelUpError, match="already picked"):
        levelup.apply(c, {**base, "swap": {"drop": drop, "learn": shared}, "magical_secrets": [shared, other]})
    assert c.dump() == snap


def test_levelup_the_same_spell_through_spells_and_magical_secrets_is_refused():
    c = _bard_5()
    plan = levelup.plan(c)
    base = legal(plan)
    shared = next(v for v in _opts(plan, "spells") if v in _opts(plan, "magical_secrets"))
    other = next(v for v in _opts(plan, "magical_secrets") if v != shared)
    with pytest.raises(levelup.LevelUpError, match="already picked"):
        levelup.apply(c, {**base, "spells": [shared], "magical_secrets": [shared, other]})


def test_levelup_the_same_cantrip_through_cantrips_and_magical_secrets_is_refused():
    c = _bard_9()
    plan = levelup.plan(c)
    base = legal(plan)
    shared = next(v for v in _opts(plan, "cantrips") if v in _opts(plan, "magical_secrets"))
    other = next(v for v in _opts(plan, "magical_secrets") if v != shared)
    with pytest.raises(levelup.LevelUpError, match="already picked"):
        levelup.apply(c, {**base, "cantrips": [shared], "magical_secrets": [shared, other]})


def test_levelup_distinct_spells_across_overlapping_kinds_still_work_and_land_once():
    c = _bard_5()
    plan = levelup.plan(c)
    base = legal(plan)
    sec = _opts(plan, "magical_secrets")
    spells = [v for v in _opts(plan, "spells") if v not in sec[:2]][:1]
    after, _ = levelup.apply(c, {**base, "spells": spells, "magical_secrets": sec[:2]})
    keys = [x["key"] for x in levelup._sheet_spells(after)]
    assert len(keys) == len(set(keys))


def test_levelup_the_collision_check_also_covers_the_resolve_path():
    c = _bard_5()
    dm, _ = levelup.apply(c, {}, defer=True)
    view = levelup._pending_view(dm)[0]["choices"]
    shared = next(o["value"] for o in view["spells"]["options"] if o["value"] in [x["value"] for x in view["magical_secrets"]["options"]])
    other = next(o["value"] for o in view["magical_secrets"]["options"] if o["value"] != shared)
    with pytest.raises(levelup.LevelUpError, match="already picked"):
        levelup.resolve(dm, {"spells": [shared], "magical_secrets": [shared, other]})


def test_levelup_a_con_drop_never_leaves_a_living_hero_at_zero_hp():
    c = level_to(hero("fighter"), 4)
    c = _with_con(c, 20)
    c.max_hp, c.hp = 5, 1
    after = _with_con(c, 8)  # -5 per level, 4 levels
    c2 = after.model_copy(deep=True)
    levelup.refresh_derived(c2, c)
    assert c2.max_hp >= 1 and c2.hp >= 1


def test_levelup_a_dying_hero_is_not_healed_by_a_level():
    c = level_to(hero("fighter"), 3)
    c.hp = 0
    out, _ = levelup.apply(c, {"hp": "average", "asi": {"strength": 2}} if False else legal(levelup.plan(c)))
    assert out.hp == 0 and out.max_hp > c.max_hp
    dm, _ = levelup.apply(c, {}, defer=True)
    assert dm.hp == 0 and dm.max_hp > c.max_hp


def test_levelup_a_conscious_hero_still_gains_the_hp_of_the_level():
    c = level_to(hero("fighter"), 3)
    c.hp = 5
    out, _ = levelup.apply(c, legal(levelup.plan(c)))
    assert out.hp == 5 + (out.max_hp - c.max_hp)


def test_levelup_resolve_with_a_non_numeric_level_is_a_clean_error_over_the_api(client, fake_dm):
    c = _campaign_with(client, state.apply_tags("[[level up]]", level_to(hero("wizard"), 3))[0])
    before = client.get(f"/api/campaigns/{c['id']}").json()["character"]
    for bad in ("four", {"a": 1}, [3]):
        r = client.post(f"/api/campaigns/{c['id']}/level-up/resolve", json={"choices": {"hp": "average", "level": bad}})
        assert r.status_code == 200 and r.json()["ok"] is False
    assert client.get(f"/api/campaigns/{c['id']}").json()["character"] == before
    with pytest.raises(levelup.LevelUpError):
        levelup.resolve(state.apply_tags("[[level up]]", level_to(hero("wizard"), 3))[0], {"hp": "average", "level": "x"})


def test_levelup_magic_and_hand_added_weapon_rows_follow_proficiency_and_ability():
    c = level_to(hero("fighter"), 4)
    base = next(a for a in c.attacks if a.name == "Longsword") if any(a.name == "Longsword" for a in c.attacks) else c.attacks[0]
    plain = c.model_copy(deep=True)
    plain.attacks = [Attack(name="Longsword", to_hit=base.to_hit, damage=base.damage, damage_type="slashing", notes=""),
                     Attack(name="Longsword +1", to_hit=base.to_hit + 1, damage=levelup._fmt_damage("1d8", levelup._split_damage(base.damage)[1] + 1), damage_type="slashing", notes=""),
                     Attack(name="Dagger of Venom", to_hit=base.to_hit - 1, damage="1d4+2", damage_type="piercing", notes=""),
                     Attack(name="Tentacle", to_hit=5, damage="1d6", damage_type="bludgeoning", notes="")]
    up, notes = levelup.apply(plain, legal(levelup.plan(plain), asi={"strength": 2}))
    rows = {a.name: a for a in up.attacks}
    gain = rows["Longsword"].to_hit - plain.attacks[0].to_hit
    assert gain >= 1  # proficiency +1 at 5 and STR +1
    assert rows["Longsword +1"].to_hit == plain.attacks[1].to_hit + gain
    assert rows["Dagger of Venom"].to_hit != plain.attacks[2].to_hit
    dmg_gain = levelup._split_damage(rows["Longsword"].damage)[1] - levelup._split_damage(plain.attacks[0].damage)[1]
    assert levelup._split_damage(rows["Longsword +1"].damage)[1] == levelup._split_damage(plain.attacks[1].damage)[1] + dmg_gain
    assert rows["Tentacle"].to_hit == 5 and rows["Tentacle"].damage == "1d6"
    assert any("Tentacle" in n and "wasn't refreshed" in n for n in notes)
    assert not any("Longsword" in n or "Dagger" in n for n in notes if "wasn't refreshed" in n)


def _blast_warlock():
    c = level_to(hero("warlock"), 1)
    c, _ = levelup.apply(c, legal(levelup.plan(c)))
    return c


def _blast_row(c):
    return next((a for a in c.attacks if a.name == "Eldritch Blast"), None)


def test_levelup_agonizing_blast_adds_charisma_to_each_beam_when_chosen_and_follows_cha():
    c = hero("warlock")
    if _blast_row(c) is None:
        pytest.skip("hero has no Eldritch Blast")
    plan = levelup.plan(c)
    inv = plan["choices"].get("invocations")
    names = [o["value"] for o in inv["options"]] if inv else []
    if "Agonizing Blast" not in names:
        pytest.skip("Agonizing Blast not offered")
    pick = legal(plan)
    pick["invocations"] = ["Agonizing Blast"] + [n for n in names if n != "Agonizing Blast"][: inv["count"] - 1]
    c2, _ = levelup.apply(c, pick)
    cha = ability_mod(c2.abilities["charisma"])
    assert _blast_row(c2).damage == (f"1d10{cha:+d}" if cha else "1d10")
    # beams scale at 5, each with the modifier; a CHA ASI moves it
    c5 = level_to(c2, 8, asi={"charisma": 2})
    cha5 = ability_mod(c5.abilities["charisma"])
    assert cha5 > cha and _blast_row(c5).damage == f"1d10{cha5:+d}" and "2 beams" in _blast_row(c5).notes


def test_levelup_a_hand_added_agonizing_blast_line_reaches_the_row_on_refresh():
    c = hero("warlock")
    if _blast_row(c) is None:
        pytest.skip("hero has no Eldritch Blast")
    c.features.append("Invocation: Agonizing Blast: add your Charisma modifier to the damage of Eldritch Blast.")
    levelup.refresh_derived(c, c.model_copy(deep=True))
    cha = ability_mod(c.abilities["charisma"])
    assert _blast_row(c).damage == (f"1d10{cha:+d}" if cha else "1d10")
