"""Final-review fixes: a stale dialog can't apply another level, bad payloads are refused (not a 500),
keeping the average settles an open HP choice, and a malformed open entry doesn't break the sheet."""

import pytest

from app import levelup
from app.character import Character

from .levelup_support import hero, legal


def test_levelup_apply_refuses_a_plan_for_another_level():
    c = hero("fighter")
    choices = legal(levelup.plan(c))
    with pytest.raises(levelup.LevelUpError, match="next level is 2, not 3"):
        levelup.apply(c, {**choices, "level": 3})
    new, _ = levelup.apply(c, {**choices, "level": 2})
    assert new.level == 2


@pytest.mark.parametrize("bad", [1.5, {"x": 1}, True and 2.0])
def test_levelup_an_unreadable_choice_is_refused_not_a_crash(bad):
    c = hero("wizard")
    with pytest.raises(levelup.LevelUpError):
        levelup.apply(c, {**legal(levelup.plan(c)), "spells": bad})


def test_levelup_keeping_the_average_settles_the_open_hp_choice():
    c = hero("fighter")
    new, _ = levelup.apply(c, {}, defer=True)
    assert any("hp" in e["open"] for e in new.pending_levelup)
    settled, _ = levelup.resolve(new, {"hp": "average", "level": 2})
    assert not any("hp" in e["open"] for e in settled.pending_levelup)
    assert settled.max_hp == new.max_hp


def test_levelup_a_malformed_open_entry_is_dropped():
    data = hero("fighter").model_dump()
    data["pending_levelup"] = [{"level": "two"}, {"level": 2, "open": []}, {"level": 2, "open": {"hp": True}}]
    c = Character.model_validate(data)
    assert c.pending_levelup == [{"level": 2, "open": {"hp": True}}]
