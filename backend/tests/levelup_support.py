"""Shared helpers for the level-up tests: build a hero, pick legal choices from a plan, level a hero up."""

from __future__ import annotations

import random

from app import builder, levelup
from app.character import ABILITIES, Character
from tests.test_table_features import _auto_choices

CLASSES = ["barbarian", "bard", "cleric", "druid", "fighter", "monk", "paladin", "ranger", "rogue", "sorcerer",
           "warlock", "wizard"]


def hero(class_id: str, race_id: str = "human", scores: dict[str, int] | None = None) -> Character:
    """A builder-made level 1 hero (suggested ability order). `scores` are the standard-array scores to use
    (before racial bonuses; a permutation of 15, 14, 13, 12, 10, 8); human adds +1 to each."""
    choices = _auto_choices(race_id, class_id)
    if scores:
        choices["abilities"] = scores
    return builder.build(builder.BuildIn.model_validate(choices))


def legal(plan: dict, asi: dict | list | str | None = None, hp: str = "average", skip: tuple[str, ...] = ()) -> dict:
    """The first legal option for every choice of a plan (ASI: +2 to the first ability with room unless given)."""
    out: dict = {"hp": hp}
    for kind, spec in plan["choices"].items():
        if kind in skip or kind in ("swap", "invocation_swap", "cantrip_swap"):
            continue
        if kind == "asi":
            if asi == "spread":  # +1 to the two lowest scores, so a long climb never hits the cap
                low = sorted(ABILITIES, key=lambda a: spec["abilities"][a]["score"])[:2]
                out["asi"] = {a: 1 for a in low}
            elif asi is not None:
                out["asi"] = asi
            else:
                ab = next(a for a in ABILITIES if spec["abilities"][a]["plus2"])
                out["asi"] = {ab: 2}
        elif kind == "subclass":
            out["subclass"] = spec["options"][0]["value"]
        else:
            out[kind] = [o["value"] for o in spec["options"][: spec["count"]]]
    return out


def level_to(c: Character, target: int, seed: int = 1, **kw) -> Character:
    rng = random.Random(seed)
    while c.level < target:
        c, _ = levelup.apply(c, legal(levelup.plan(c), **kw), rng)
    return c
