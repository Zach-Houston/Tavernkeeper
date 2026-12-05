"""Helpers for the rules tests: scripted dice and ready-made heroes. No model involved."""

from app.character import Character
from app.content import load_template


class Scripted:
    """A stand-in for random.Random whose dice come out exactly as scripted, in the order rolled."""

    def __init__(self, *faces: int):
        self.faces = list(faces)

    def randint(self, low: int, high: int) -> int:
        face = self.faces.pop(0)
        assert low <= face <= high, f"scripted face {face} doesn't fit a d{high}"
        return face

    def done(self) -> bool:
        return not self.faces


def fighter(**fields) -> Character:
    """Rowan Hale, level 1 Fighter (12 HP, AC 18, Longsword +5 for 1d8+5, CON +2)."""
    c = Character.model_validate(load_template("briarhollow")["character"])
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def wizard(**fields) -> Character:
    """Cassian Vell, level 1 Wizard with two 1st-level slots and Magic Missile, Shield, Detect Magic."""
    c = Character.model_validate(load_template("seventh-lamp")["character"])
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def at_level(c: Character, class_name: str, level: int, **abilities: int) -> Character:
    """A fresh sheet of another class and level, with slots and features worked out from the tables."""
    data = c.dump()
    data.update({"class": class_name, "level": level, "hit_dice": f"{level}d{c.hit_dice.split('d')[1]}",
                 "spell_slots": [], "resources": [], "rules_init": False, "pact_magic": False})
    data["abilities"] = {**data["abilities"], **abilities}
    return Character.model_validate(data)
