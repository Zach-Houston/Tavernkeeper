"""Warlock Mystic Arcanum (SRD 5.1): the 6th/7th/8th/9th-level spell chosen at 11/13/15/17 is cast once per long
rest without a spell slot, never at a higher level. `[[cast]]` and the referee's declared cast behave the same."""

from __future__ import annotations

import pytest

from app import declared, levelup, rules, state
from app.character import Character

from .levelup_support import hero, level_to
from .rules_support import Scripted


@pytest.fixture(scope="module")
def lock11() -> Character:
    return level_to(hero("warlock"), 11)


def _arcanum_spell(c: Character, spell_level: int = 6) -> str:
    return next(s["name"] for s in levelup._sheet_spells(c) if s["arcanum"] and s["level"] == spell_level)


def _res(c: Character, spell_level: int = 6):
    return rules.find_resource(c, f"Mystic Arcanum ({rules.ordinal(spell_level)} level)")


def _slots(c: Character) -> list[int]:
    return [s.remaining for s in c.spell_slots]


def test_arcanum_cast_spends_the_use_not_a_pact_slot(lock11):
    c = lock11.model_copy(deep=True)
    spell = _arcanum_spell(c)
    slots = _slots(c)
    assert _res(c).remaining == 1
    out = state._cast(c, spell)
    assert out["ok"] is True and "Mystic Arcanum" in out["text"] and out["slot_level"] == 6
    assert _res(c).remaining == 0 and _slots(c) == slots  # no pact slot spent


def test_arcanum_cast_through_the_tag_path(lock11):
    c, changes = state.apply_tags(f"[[cast {_arcanum_spell(lock11)}]]", lock11.model_copy(deep=True))
    assert changes[0]["ok"] is True and _res(c).remaining == 0 and _slots(c) == _slots(lock11)


def test_arcanum_is_refused_when_already_used_and_spends_nothing(lock11):
    c = lock11.model_copy(deep=True)
    spell = _arcanum_spell(c)
    state._cast(c, spell)
    slots = _slots(c)
    out = state._cast(c, spell)
    assert out["ok"] is False and out["refused"] and "already used" in out["text"]
    assert _res(c).remaining == 0 and _slots(c) == slots


def test_arcanum_cannot_be_upcast_or_cast_lower(lock11):
    c = lock11.model_copy(deep=True)
    spell = _arcanum_spell(c)
    for lvl in ("7th level", "9th level", "at 5th level"):
        out = state._cast(c, f"{spell} {lvl}")
        assert out["ok"] is False, lvl
    assert _res(c).remaining == 1 and _slots(c) == _slots(lock11)
    assert state._cast(c, f"{spell} at 6th level")["ok"] is True


def test_arcanum_comes_back_on_a_long_rest_only(lock11):
    c = lock11.model_copy(deep=True)
    state._cast(c, _arcanum_spell(c))
    state._rest(c, "short")
    assert _res(c).remaining == 0
    assert state._cast(c, _arcanum_spell(c))["ok"] is False
    state._rest(c, "long")
    assert _res(c).remaining == 1
    assert state._cast(c, _arcanum_spell(c))["ok"] is True


def test_each_arcanum_level_has_its_own_use():
    c = level_to(hero("warlock"), 13)
    six, seven = _arcanum_spell(c, 6), _arcanum_spell(c, 7)
    assert state._cast(c, six)["ok"] and state._cast(c, seven)["ok"]
    assert _res(c, 6).remaining == 0 and _res(c, 7).remaining == 0
    assert not state._cast(c, six)["ok"] and not state._cast(c, seven)["ok"]


def test_declared_cast_path_spends_the_arcanum_use(lock11):
    c = lock11.model_copy(deep=True)
    spell = _arcanum_spell(c)
    slots = _slots(c)
    done = declared.apply(c, {"spell": spell}, Scripted())
    assert done["changes"][0]["ok"] is True and "Mystic Arcanum" in done["changes"][0]["text"]
    assert _res(c).remaining == 0 and _slots(c) == slots
    assert ("cast", rules.spell_key(spell)) in done["skip"]
    again = declared.apply(c, {"spell": spell}, Scripted())
    assert again["changes"][0]["ok"] is False and "refused" in again["note"]
    assert _res(c).remaining == 0 and _slots(c) == slots


def test_a_pact_slot_spell_still_spends_a_slot(lock11):
    c = lock11.model_copy(deep=True)
    regular = next(s for s in levelup._sheet_spells(c) if s["level"] >= 1 and not s["arcanum"] and not s["always"])
    before = sum(_slots(c))
    out = state._cast(c, regular["name"])
    assert out["ok"] is True and sum(_slots(c)) == before - 1 and _res(c).remaining == 1


def test_a_non_warlock_cannot_cast_a_spell_it_only_labels_arcanum():
    w = level_to(hero("wizard"), 11)
    w.spells.append("Mass Suggestion (level 6, mystic arcanum): x")
    w.resources = [r for r in w.resources if "Arcanum" not in r.name]
    slots = [s.remaining for s in w.spell_slots if s.level == 6]
    out = state._cast(w, "Mass Suggestion")
    assert "Mystic Arcanum" not in out["text"]
    assert not any("Arcanum" in r.name for r in w.resources)
    assert [s.remaining for s in w.spell_slots if s.level == 6] == [x - 1 if out["ok"] else x for x in slots]
