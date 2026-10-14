"""Dice expression parsing and rolling.

Supported syntax (case-insensitive, spaces ignored):
    1d20+5        2d6 + 1d4 - 1        d8
    2d20kh1+3     (keep highest 1: advantage)
    2d20kl1       (keep lowest 1: disadvantage)
    4d6kh3        (keep highest 3)
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field

MAX_DICE = 100
MAX_SIDES = 1000

_TERM_RE = re.compile(r"\s*([+-])?\s*(?:(\d*)d(\d+)(?:(kh|kl)(\d+))?|(\d+))\s*", re.IGNORECASE)
_DICE_RE = re.compile(r"(\d*)d(\d+)", re.IGNORECASE)


class DiceError(ValueError):
    pass


@dataclass
class Term:
    sign: int
    count: int = 0  # 0 means a flat constant
    sides: int = 0
    keep: str | None = None  # "kh" or "kl"
    keep_n: int | None = None
    constant: int = 0

    @property
    def is_dice(self) -> bool:
        return self.count > 0

    def label(self) -> str:
        if not self.is_dice:
            return str(self.constant)
        keep = f"{self.keep}{self.keep_n}" if self.keep else ""
        return f"{self.count}d{self.sides}{keep}"


@dataclass
class TermResult:
    term: Term
    rolls: list[int] = field(default_factory=list)
    kept: list[int] = field(default_factory=list)

    @property
    def value(self) -> int:
        base = sum(self.kept) if self.term.is_dice else self.term.constant
        return self.term.sign * base


@dataclass
class RollResult:
    expression: str
    terms: list[TermResult]

    @property
    def total(self) -> int:
        return sum(t.value for t in self.terms)

    @property
    def natural(self) -> int | None:
        """The kept face of the first d20 term, if it keeps exactly one die."""
        for t in self.terms:
            if t.term.is_dice and t.term.sides == 20 and len(t.kept) == 1:
                return t.kept[0]
        return None

    def breakdown(self) -> str:
        parts: list[str] = []
        for i, t in enumerate(self.terms):
            sign = "-" if t.term.sign < 0 else "+"
            if t.term.is_dice:
                if t.term.keep:
                    faces = ", ".join(str(r) for r in t.rolls)
                    body = f"{t.term.label()}[{faces}→{sum(t.kept)}]"
                else:
                    body = f"{t.term.label()}[{', '.join(str(r) for r in t.rolls)}]"
            else:
                body = str(t.term.constant)
            if i == 0:
                parts.append(body if sign == "+" else f"-{body}")
            else:
                parts.append(f"{sign} {body}")
        return " ".join(parts)

    def to_dict(self) -> dict:
        return {
            "expression": self.expression,
            "total": self.total,
            "natural": self.natural,
            "breakdown": self.breakdown(),
            "terms": [
                {"label": t.term.label(), "sign": t.term.sign, "rolls": t.rolls, "kept": t.kept}
                for t in self.terms
            ],
        }


def parse(expression: str) -> list[Term]:
    s = (expression or "").strip().lower()
    if not s:
        raise DiceError("Empty dice expression")
    terms: list[Term] = []
    pos = 0
    while pos < len(s):
        m = _TERM_RE.match(s, pos)
        if not m or m.end() == pos:
            raise DiceError(f"Invalid dice expression: {expression!r}")
        op, count, sides, keep, keep_n, const = m.groups()
        if terms and not op:
            raise DiceError(f"Missing + or - in dice expression: {expression!r}")
        sign = -1 if op == "-" else 1
        if sides is not None:
            n = int(count) if count else 1
            faces = int(sides)
            if not 1 <= n <= MAX_DICE:
                raise DiceError(f"Dice count must be 1-{MAX_DICE}")
            if not 2 <= faces <= MAX_SIDES:
                raise DiceError(f"Dice sides must be 2-{MAX_SIDES}")
            k = int(keep_n) if keep else None
            if k is not None and not 1 <= k <= n:
                raise DiceError(f"Can't keep {k} of {n} dice")
            terms.append(Term(sign=sign, count=n, sides=faces, keep=keep, keep_n=k))
        else:
            terms.append(Term(sign=sign, constant=int(const)))
        pos = m.end()
    return terms


def roll(expression: str, rng: random.Random | None = None) -> RollResult:
    rng = rng or random.SystemRandom()
    results: list[TermResult] = []
    for term in parse(expression):
        if not term.is_dice:
            results.append(TermResult(term))
            continue
        faces = [rng.randint(1, term.sides) for _ in range(term.count)]
        kept = faces
        if term.keep == "kh":
            kept = sorted(faces, reverse=True)[: term.keep_n]
        elif term.keep == "kl":
            kept = sorted(faces)[: term.keep_n]
        results.append(TermResult(term, rolls=faces, kept=kept))
    return RollResult(expression=normalize(expression), terms=results)


def normalize(expression: str) -> str:
    return re.sub(r"\s+", "", expression).lower()


def with_modifier(dice: str, modifier: int) -> str:
    if modifier == 0:
        return dice
    return f"{dice}{modifier:+d}"


def double_dice(expression: str) -> str:
    """Double the number of dice for a critical hit: 1d8+3 -> 2d8+3."""
    return _DICE_RE.sub(lambda m: f"{int(m.group(1) or 1) * 2}d{m.group(2)}", expression)
