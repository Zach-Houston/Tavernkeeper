import random

import pytest

from app import dice, rolls
from app.character import Character, proficiency_bonus, skill_modifier
from app.content import load_template


def rng(seed=1):
    return random.Random(seed)


def test_parse_and_roll_bounds():
    for _ in range(200):
        r = dice.roll("2d6+3", rng(_))
        assert 5 <= r.total <= 15
    assert dice.roll("5").total == 5
    assert dice.roll("1d4 - 1d4 - 2", rng()).total <= 1


def test_keep_highest_and_lowest():
    for seed in range(50):
        adv = dice.roll("2d20kh1", rng(seed))
        assert adv.terms[0].kept == [max(adv.terms[0].rolls)]
        assert adv.natural == adv.total
        dis = dice.roll("2d20kl1", rng(seed))
        assert dis.terms[0].kept == [min(dis.terms[0].rolls)]


@pytest.mark.parametrize("bad", ["", "d", "2d", "1d20++3", "1d1", "1d20 3", "101d6", "3d6kh4", "abc"])
def test_invalid_expressions(bad):
    with pytest.raises(dice.DiceError):
        dice.parse(bad)


def test_double_dice():
    assert dice.double_dice("1d8+5") == "2d8+5"
    assert dice.double_dice("d6+2d4") == "2d6+4d4"


def test_parse_tags():
    text = (
        "The goblin leaps! [[roll 1d20+4 | Goblin scimitar vs AC 18]] "
        "[[check Wisdom (Perception) DC 15 adv]] [[save Dex DC 12]] [[attack Longsword AC 15]] "
        "[[roll garbage | ignored]]"
    )
    reqs = rolls.parse_tags(text)
    assert [r.kind for r in reqs] == ["roll", "check", "save", "attack"]
    assert reqs[0].expression == "1d20+4" and reqs[0].label == "Goblin scimitar vs AC 18"
    assert reqs[1].target == "Wisdom (Perception)" and reqs[1].dc == 15 and reqs[1].mode == "advantage"
    assert reqs[2].target == "Dex" and reqs[2].dc == 12
    assert reqs[3].target == "Longsword" and reqs[3].ac == 15


def premade() -> Character:
    return Character.model_validate(load_template("briarhollow")["character"])


def test_character_modifiers():
    c = premade()
    assert proficiency_bonus(1) == 2 and proficiency_bonus(5) == 3
    assert skill_modifier(c, "perception") == 3  # WIS 13 (+1) + proficiency 2
    assert skill_modifier(c, "stealth") == 1  # DEX 13, not proficient


def test_resolve_check_uses_sheet():
    c = premade()
    req = rolls.parse_tags("[[check Perception DC 15]]")[0]
    res = rolls.resolve_player(req, c, rng(3))
    assert res["label"] == "Wisdom (Perception) check"
    assert res["roll"]["expression"] == "1d20+3"
    assert res["success"] == (res["total"] >= 15)
    assert "vs DC 15" in res["summary"]


def test_resolve_attack_hit_rolls_damage_and_crit_doubles():
    c = premade()
    req = rolls.parse_tags("[[attack longsword AC 1]]")[0]
    for seed in range(100):
        res = rolls.resolve_player(req, c, rng(seed))
        if res["natural"] == 1:
            assert not res["success"] and "damage" not in res
            continue
        assert res["success"]
        expected = "2d8+5" if res["crit"] else "1d8+5"
        assert res["damage"]["roll"]["expression"] == expected


def test_death_save_and_initiative():
    c = premade()
    death = rolls.resolve_player(rolls.parse_tags("[[save Death]]")[0], c, rng())
    assert death["dc"] == 10 and death["roll"]["expression"] == "1d20"
    init = rolls.resolve_player(rolls.parse_tags("[[check Initiative]]")[0], c, rng())
    assert init["label"] == "Initiative check" and init["roll"]["expression"] == "1d20+1"
