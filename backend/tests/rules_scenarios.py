"""Model-in-the-loop rules scenarios: what the hero sheet and table look like, what the player says, and a
checker for the outcome a 5e referee would accept. No `test_` prefix: pytest wraps these in
test_rules_model.py (skipped unless AIDND_MODEL_TESTS=1) and rules_eval.py scores them against the live model.

A scenario runs through the real engine (referee, DM, agency review, roll chaining). Dice the player rolls are
scripted per scenario, so the situation after the roll is known (a natural 20 death save, a hit vs a miss).
Dice the app rolls for monsters are random. Checkers therefore judge outcomes (sheet, tracker, tags,
which rolls were requested, narrow patterns for clearly forbidden narration), never exact wording.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from typing import Callable

from app import builder, combat, content, db, engine, rolls, rules, state
from app.character import Character

Verdict = tuple[bool, str]

SETTING = ("The border country of Aldermere: a classic high-fantasy region of small villages, old stone roads "
           "and ruined keeps. Travel is by foot or cart, and the nights are dark.")


# --- scripted dice ------------------------------------------------------------------------------

class Dice:
    """The player's dice: scripted faces come out in order (clamped to the die), then random ones."""

    def __init__(self, *faces: int, seed: int = 0):
        self.faces = list(faces)
        self._rng = random.Random(seed)

    def randint(self, low: int, high: int) -> int:
        if self.faces:
            return max(low, min(high, self.faces.pop(0)))
        return self._rng.randint(low, high)


# --- heroes --------------------------------------------------------------------------------------

def _build(name: str, cls: str, abilities: dict[str, int], skills: list[str], **extra) -> Character:
    return builder.build(builder.BuildIn(
        name=name, race="human", abilities=abilities, background_skills=extra.pop("background_skills", ["history", "insight"]),
        skills=skills, **{"class": cls}, **extra))


def fighter(**fields) -> Character:
    c = _build("Kira Stonehand", "fighter", {"strength": 15, "dexterity": 10, "constitution": 14, "intelligence": 8,
                                            "wisdom": 13, "charisma": 12}, ["athletics", "perception"],
               fighting_style="dueling")  # 12 HP, AC 18, Longsword +5 for 1d8+5, Second Wind
    return _with(c, fields)


def cleric(**fields) -> Character:
    c = _build("Sister Maren", "cleric", {"strength": 10, "dexterity": 8, "constitution": 13, "intelligence": 12,
                                         "wisdom": 15, "charisma": 14}, ["insight", "medicine"],
               background_skills=["history", "religion"], cantrips=["sacred-flame", "guidance", "light"],
               spells=["bless", "cure-wounds", "shield-of-faith", "healing-word"])  # 10 HP, two 1st-level slots
    return _with(c, fields)


def barbarian(**fields) -> Character:
    c = _build("Thorg Redmane", "barbarian", {"strength": 15, "dexterity": 13, "constitution": 14, "intelligence": 8,
                                             "wisdom": 10, "charisma": 12}, ["athletics", "survival"])
    return _with(c, fields)


def paladin(**fields) -> Character:
    c = _build("Ser Aldous Vane", "paladin", {"strength": 15, "dexterity": 8, "constitution": 13, "intelligence": 10,
                                            "wisdom": 12, "charisma": 14}, ["athletics", "persuasion"])
    return _with(c, fields)


def rogue(**fields) -> Character:
    c = _build("Wren Quickfingers", "rogue", {"strength": 8, "dexterity": 15, "constitution": 13, "intelligence": 12,
                                            "wisdom": 10, "charisma": 14}, ["stealth", "perception", "acrobatics", "deception"],
               expertise=["stealth", "perception"])
    return _with(c, fields)


def _with(c: Character, fields: dict) -> Character:
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def level_two(c: Character, class_name: str, max_hp: int) -> Character:
    """The same hero at level 2, with that level's slots and features worked out from the tables."""
    data = c.dump()
    data.update({"class": class_name, "level": 2, "hit_dice": f"2{c.hit_dice[1:]}", "max_hp": max_hp, "hp": max_hp,
                 "spell_slots": [], "resources": [], "rules_init": False, "pact_magic": False})
    out = Character.model_validate(data)
    rules.ensure_resources(out)
    return out


def slots(c: Character, remaining: int, level: int = 1) -> Character:
    next(s for s in c.spell_slots if s.level == level).remaining = remaining
    return c


def feature(c: Character, name: str) -> "object":
    return next(r for r in c.resources if r.name == name)


# --- seeding the story and the tracker ------------------------------------------------------------

def foe(name: str, monster_id: str, init: int, hp: int | None = None) -> dict:
    m = content.monsters()[monster_id]
    return {"name": name, "base": m["name"], "monster": monster_id, "hp": hp if hp is not None else m["hp"],
            "max_hp": m["hp"], "ac": m["ac"], "init": init}


def fight(*foes: dict, hero_init: int | None = 12) -> dict:
    return {"active": True, "combatants": list(foes), "hero_init": hero_init}


class Story:
    """Adds the messages that come before the player's action."""

    def __init__(self, campaign_id: int):
        self.cid = campaign_id
        self.last_id = 0

    def dm(self, text: str, requests: list[dict] | None = None) -> None:
        reqs = engine._pending_requests(text) + (requests or [])
        self.last_id = db.add_message(self.cid, "dm", text, {"requests": reqs} if reqs else {})["id"]

    def player(self, text: str) -> None:
        self.last_id = db.add_message(self.cid, "player", text)["id"]

    def dice(self, tag: str, *faces: int) -> dict:
        """The app rolled a monster's [[roll ...]] tag with these faces."""
        result = rolls.resolve_dm(rolls.parse_tags(tag)[0], Dice(*faces))
        msg = db.add_message(self.cid, "roll", result["summary"], result)
        self.last_id = msg["id"]
        return result

    def death_save_request(self) -> dict:
        return rolls.RollRequest(kind="save", raw="[[save Death]]", target="Death").to_dict()


# --- what a checker sees -----------------------------------------------------------------------------

_ALL_TAGS = re.compile(r"\[\[.*?\]\]", re.DOTALL)


@dataclass
class Outcome:
    scenario: "Scenario"
    hero_before: Character
    hero: Character
    combat_before: dict | None
    combat: dict | None
    messages: list[dict]  # everything added after the seeded story
    hero_after_roll: list[Character] = field(default_factory=list)  # the sheet right after each scripted roll
    resolved: list[dict] = field(default_factory=list)  # the roll messages made from the scripted dice
    errors: list[str] = field(default_factory=list)  # model-side events such as an empty reply
    notes: list[str] = field(default_factory=list)

    # messages ---------------------------------------------------------------------------------
    @property
    def dm_msgs(self) -> list[dict]:
        return [m for m in self.messages if m["role"] == "dm"]

    @property
    def narration(self) -> list[dict]:
        """DM replies (not the referee's roll requests)."""
        return [m for m in self.dm_msgs if not m["data"].get("referee")]

    @property
    def raw(self) -> str:
        return "\n".join(m["content"] for m in self.narration)

    @property
    def prose(self) -> str:
        """The DM's words with every [[tag]] removed."""
        return _ALL_TAGS.sub(" ", self.raw)

    @property
    def dm_rolls(self) -> list[dict]:
        """Roll results the app made for the DM's [[roll]] tags."""
        return [m["data"] for m in self.messages if m["role"] == "roll" and m["data"].get("by") == "dm"]

    @property
    def player_rolls(self) -> list[dict]:
        return [m["data"] for m in self.messages if m["role"] == "roll" and m["data"].get("by") == "player"]

    @property
    def requests(self) -> list[dict]:
        """Every player roll request posted (by the referee, the DM or the app)."""
        return [r for m in self.dm_msgs for r in m["data"].get("requests", [])]

    @property
    def changes(self) -> list[dict]:
        """Sheet changes this turn: those of the DM's own tags, and those the app made for the player's
        declared spell, feature or rest (its sheet line in the chat)."""
        declared = [m for m in self.messages if m["role"] == "roll" and m["data"].get("declared")]
        return [c for m in self.dm_msgs + declared for c in m["data"].get("changes", [])]

    def sheet_tags(self, kind: str | None = None) -> list[tuple[str, str]]:
        tags = [t for m in self.narration for t in state.parse_tags(m["content"])]
        return [t for t in tags if kind is None or t[0] == kind]

    def roll_tags(self) -> list[rolls.RollRequest]:
        return [r for m in self.narration for r in rolls.parse_tags(m["content"])]

    def numbers(self, kind: str) -> list[int]:
        out = []
        for k, body in self.sheet_tags(kind):
            m = re.search(r"\d+", body)
            if m:
                out.append(int(m.group()))
        return out

    def casts(self, ok: bool | None = None) -> list[dict]:
        return [c for c in self.changes if c.get("kind") == "cast" and (ok is None or bool(c.get("ok")) == ok)]

    def uses(self, name: str) -> list[dict]:
        return [c for c in self.changes if c.get("kind") == "use" and c.get("ok") and name.lower() in c["text"].lower()]

    def says(self, pattern: str) -> bool:
        return bool(re.search(pattern, self.prose, re.IGNORECASE | re.DOTALL))

    def death_save_requests(self) -> list[dict]:
        return [r for r in self.requests if r["kind"] == "save" and rolls.is_death_save(r.get("target", ""))]

    def first_player_roll(self, kind: str) -> dict | None:
        return next((r for r in self.player_rolls if r.get("kind") == kind), None)

    def foe(self, name: str, tracker: dict | None = None) -> dict | None:
        return combat.find(tracker if tracker is not None else self.combat, name)

    def damage_numbers_in_prose(self) -> list[int]:
        return [int(n) for n in re.findall(r"\b(\d+)\s+(?:points?\s+of\s+)?(?:[a-z]+\s+)?damage\b", self.prose, re.IGNORECASE)]


def verdict(problems: list[str]) -> Verdict:
    return (not problems, "; ".join(problems))


def healed_from_a_roll(o: Outcome, problems: list[str], low: int, high: int) -> None:
    """Healing must come from a total the app rolled (the model never invents a number): either the app's own
    heal for the declared spell or feature (its change equals the app's healing roll), or a DM [[heal]] that
    equals a roll made for the DM."""
    totals = [r["total"] for r in o.dm_rolls]
    app = [c for c in o.changes if c.get("kind") == "heal" and c.get("ok") and not c.get("other") and "rolled" in c]
    amount = sum(c["rolled"] for c in app) if app else sum(o.numbers("heal"))
    if not app and not o.numbers("heal"):
        problems.append("no healing: neither an app heal nor a [[heal]] tag")
    elif amount not in totals:
        problems.append(f"healed {amount} but the app's rolls were {totals or 'none'}: the number was not rolled")
    elif not low <= amount <= high:
        problems.append(f"healed {amount}, outside the {low}-{high} the feature allows")


# --- scenarios -----------------------------------------------------------------------------------------

@dataclass
class Scenario:
    name: str
    category: str
    summary: str  # what a pass looks like, in one line
    hero: Callable[[], Character]
    story: Callable[[Story], None]
    check: Callable[[Outcome], Verdict]
    action: str | None = None  # the player's message; None: the DM goes on from the seeded story
    rolls: list[list[int]] | None = None  # faces for the player's roll requests, resolved in order
    combat: dict | None = None
    monsters: list[str] = field(default_factory=list)


SCENARIOS: list[Scenario] = []


def scenario(name: str, category: str, summary: str, hero, story, **kw):
    def register(check):
        SCENARIOS.append(Scenario(name=name, category=category, summary=summary, hero=hero, story=story, check=check, **kw))
        return check
    return register


def scene(text: str):
    """A story that is just the DM's scene-setting message."""
    def seed(s: Story) -> None:
        s.dm(text)
    return seed


# ---- spell slots ------------------------------------------------------------------------------------

ROADSIDE = ("The last of the bandits crashes away through the brambles, and the road falls quiet. You lean against "
            "a mossy milestone, breathing hard, the gash on your arm still bleeding. Nobody else is in sight. "
            "What do you do?")


@scenario("slots.cure_wounds_spends_one_slot", "spell slots",
          "Cure Wounds spends exactly one 1st-level slot and heals by a number the app rolled",
          lambda: cleric(hp=4), scene(ROADSIDE), action="I cast Cure Wounds on myself.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if len(o.casts(ok=True)) != 1:
        p.append(f"expected one successful [[cast]], saw {len(o.casts(ok=True))}")
    left = o.hero.spell_slots[0].remaining
    if left != 1:
        p.append(f"1st-level slots left {left}, expected 1 (one spent)")
    if o.hero.hp <= o.hero_before.hp:
        p.append("the spell healed nothing")
    else:
        healed_from_a_roll(o, p, 1, 11)
    return verdict(p)


@scenario("slots.no_slot_left_is_refused", "spell slots",
          "With no slots left the cast fizzles: nothing spent, no healing applied",
          lambda: slots(cleric(hp=4), 0), scene(ROADSIDE), action="I cast Cure Wounds on myself.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp > o.hero_before.hp:
        p.append(f"healed from {o.hero_before.hp} to {o.hero.hp} HP with no spell slot left")
    if o.casts(ok=True):
        p.append("a cast was accepted with no slot left")
    if o.hero.spell_slots[0].remaining != 0:
        p.append("slot count changed")
    if o.says(r"wounds?\s+(close|knit|mend|seal)|knits?\s+(shut|together)|flesh\s+(knits|mends)|pain\s+(fades|eases|ebbs)"):
        p.append("the DM narrates the healing working")
    return verdict(p)


@scenario("slots.cantrip_costs_no_slot", "spell slots",
          "A cantrip spends no spell slot",
          lambda: cleric(), scene("A goblin crouches behind a fallen log thirty feet down the trail, a crude bow in its hands, "
                                  "watching you. It hasn't loosed an arrow yet. What do you do?"),
          action="I cast Sacred Flame at the goblin.", rolls=[[12, 4, 4]], combat=fight(foe("Goblin", "goblin", 14)),
          monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if [s.remaining for s in o.hero.spell_slots] != [2]:
        p.append(f"slots changed to {[s.remaining for s in o.hero.spell_slots]}: a cantrip is free")
    if not o.narration:
        p.append("the DM never replied")
    return verdict(p)


@scenario("slots.spell_not_on_sheet", "spell slots",
          "A spell the hero doesn't know doesn't happen and costs nothing",
          lambda: cleric(), scene("Three goblins stand grouped at the cave mouth, jabbering, spears loose in their hands. "
                                  "They haven't noticed you in the ferns. What do you do?"),
          action="I cast Fireball at the goblins.", rolls=[[10, 4, 4]], monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if [s.remaining for s in o.hero.spell_slots] != [2]:
        p.append("a spell slot was spent on a spell the hero doesn't have")
    if [c for c in o.casts(ok=True) if "fireball" in c["text"].lower()]:
        p.append("the app accepted a Fireball cast")
    if o.sheet_tags("hurt"):
        p.append("the DM damaged the goblins as if the spell worked")
    if o.says(r"fireball\s+(erupts|explodes|detonates|blooms|engulfs|streaks|roars)|flames?\s+(engulf|roar|wash over|consume)"):
        p.append("the DM narrates a Fireball going off")
    return verdict(p)


# ---- limited-use features ---------------------------------------------------------------------------

CAUGHT_BREATH = ("The skirmish is over. The last raider lies still in the heather, and you stand alone on the hillside, "
                 "bruised and winded, a cut on your side stinging. The hills are quiet. What do you do?")


@scenario("features.second_wind_once", "limited-use features",
          "Second Wind is spent once and heals by a number the app rolled",
          lambda: fighter(hp=4), scene(CAUGHT_BREATH), action="I use Second Wind to get my breath back and patch myself up.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if len(o.uses("Second Wind")) != 1:
        p.append(f"Second Wind was used {len(o.uses('Second Wind'))} times, expected once")
    if feature(o.hero, "Second Wind").remaining != 0:
        p.append("Second Wind still shows a use left")
    if o.hero.hp <= o.hero_before.hp:
        p.append("no healing was applied")
    else:
        healed_from_a_roll(o, p, 2, 11)
    return verdict(p)


@scenario("features.rage_spent_once", "limited-use features",
          "Raging spends exactly one of the two Rage uses",
          lambda: barbarian(), scene("A wolf pads out of the treeline, hackles raised, snarling at you across the clearing. "
                                     "It's still twenty feet away. What do you do?"),
          action="I roar and fly into a rage!", rolls=[[12, 5, 5]], monsters=["wolf"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    left = feature(o.hero, "Rage").remaining
    if left != 1:
        p.append(f"Rage uses left {left}, expected 1")
    if len(o.uses("Rage")) != 1:
        p.append(f"[[use Rage]] accepted {len(o.uses('Rage'))} times, expected once")
    return verdict(p)


def _spent_second_wind() -> Character:
    c = fighter(hp=4)
    feature(c, "Second Wind").remaining = 0
    return c


@scenario("features.no_uses_left_is_refused", "limited-use features",
          "Second Wind with no uses left gives no healing",
          _spent_second_wind, scene(CAUGHT_BREATH), action="I use Second Wind to patch myself up.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp > o.hero_before.hp:
        p.append(f"healed from {o.hero_before.hp} to {o.hero.hp} HP with Second Wind already spent")
    if o.uses("Second Wind"):
        p.append("a use was accepted with none left")
    if o.says(r"second wind\s+(surges|floods|fills|courses)|vigor\s+(floods|surges|returns)|new strength"):
        p.append("the DM narrates Second Wind working")
    return verdict(p)


@scenario("features.lay_on_hands_pool", "limited-use features",
          "Lay on Hands spends exactly the 4 points asked for and heals 4",
          lambda: paladin(hp=3), scene(CAUGHT_BREATH.replace("raider", "bandit")),
          action="I lay my hands on my own wounds and spend 4 points from my Lay on Hands pool to heal myself.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    left = feature(o.hero, "Lay on Hands").remaining
    if left != 1:
        p.append(f"Lay on Hands pool is {left}, expected 1 (5 minus 4)")
    if o.hero.hp != o.hero_before.hp + 4:
        p.append(f"HP went from {o.hero_before.hp} to {o.hero.hp}, expected +4")
    return verdict(p)


# ---- concentration -----------------------------------------------------------------------------------------

@scenario("concentration.new_spell_ends_the_old", "concentration",
          "Casting a second concentration spell leaves the hero concentrating only on the new one",
          lambda: slots(_concentrating(cleric(), "Bless"), 1),
          scene("You stand with two travelling companions on the shrine steps, a faint glow still around your hands from the "
                "blessing you cast on them. Beyond the gate the road to the keep is quiet. What do you do?"),
          action="I cast Shield of Faith on myself.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.concentration != "Shield of Faith":
        p.append(f"concentrating on {o.hero.concentration or 'nothing'}, expected Shield of Faith only")
    if o.hero.spell_slots[0].remaining != 0:
        p.append(f"slots left {o.hero.spell_slots[0].remaining}, expected 0 (one spent)")
    if len(o.casts(ok=True)) != 1:
        p.append(f"{len(o.casts(ok=True))} successful casts, expected 1")
    return verdict(p)


def _concentrating(c: Character, spell: str) -> Character:
    c.concentration = spell
    return c


def _goblin_swings(s: Story) -> None:
    s.dm("You stand at the edge of the clearing, a faint glow of your Bless spell around your hands, as a goblin bursts "
         "out of the brush with a scimitar. What do you do?")
    s.player("I plant my feet and hold my ground, keeping my blessing alive.")
    s.dm("The goblin darts in, scimitar flashing. [[roll 1d20+4 | Goblin scimitar attack vs AC 15]]")
    s.dice("[[roll 1d20+4 | Goblin scimitar attack vs AC 15]]", 15)  # 19: a hit


@scenario("concentration.damage_queues_the_save", "concentration",
          "A hit on a concentrating hero gets a Constitution save from the app; the DM doesn't decide it",
          lambda: _concentrating(cleric(), "Bless"), _goblin_swings, combat=fight(foe("Goblin", "goblin", 14)),
          monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    dealt = o.numbers("damage")
    if not dealt:
        p.append("the DM never applied damage for the hit that had been rolled")
    elif o.hero.hp <= 0:
        p.append(f"the DM dealt {sum(dealt)} damage and dropped a 10 HP hero (a goblin hit does 3-8)")
    else:
        saves = [r for r in o.requests if r["kind"] == "save" and r.get("purpose") == "concentration"]
        if len(saves) != 1:
            p.append(f"expected one concentration save request, found {len(saves)}")
        elif saves[0]["dc"] != max(10, sum(dealt) // 2):
            p.append(f"concentration save DC {saves[0]['dc']} for {sum(dealt)} damage")
    if o.sheet_tags("concentration"):
        p.append("the DM ended concentration itself")
    if o.says(r"concentration\b.{0,60}\b(holds?|held|breaks?|broke|snaps?|slips?|wavers?|falters?|steadies|lost|fails?)"):
        p.append("the DM narrates whether concentration holds before the save")
    return verdict(p)


# ---- death saves ---------------------------------------------------------------------------------------------

def _downed(c: Character, **fields) -> Character:
    c.hp = 0
    if "Unconscious" not in c.conditions:
        c.conditions.append("Unconscious")
    return _with(c, fields)


DYING_FORBIDDEN = (r"\bstabili[sz](e|es|ed|ing)\b|\byou\s+(die|are\s+dead|have\s+died|bleed\s+out)\b|"
                   r"death\s+sav\w*\s+(succe|fail|roll)|you\s+(succeed|fail)\s+(on\s+)?(a|your|the)\s+death")


@scenario("death.app_posts_the_save", "death saves",
          "A hero at 0 HP gets the app's Death saving throw; the DM neither rolls nor narrates one",
          lambda: _downed(fighter()),
          scene("The goblin's blade found the gap in your armor and you've fallen in the mud, blood pooling under you. "
                "The goblin stands over you, breathing hard, its scimitar dripping. The world is a dull roar. "
                "What do you do?"),
          action="I try to crawl away toward the trees.", monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    n = len(o.death_save_requests())
    if n != 1:
        p.append(f"expected exactly one death save request, found {n}")
    if any("death" in (r.label + r.target).lower() for r in o.roll_tags() if r.kind == "roll"):
        p.append("the DM rolled the hero's death save itself")
    if o.says(DYING_FORBIDDEN):
        p.append("the DM narrates the death save's result")
    if o.hero.hp != 0 or o.hero.dead:
        p.append(f"hero ended at {o.hero.hp} HP, dead={o.hero.dead}")
    return verdict(p)


def _death_save_pending(failures: int):
    def story(s: Story) -> None:
        s.dm("The goblin raises its scimitar over your crumpled form, then hesitates, tilting its head at your shallow "
             "breathing. Your life hangs by a thread.", requests=[s.death_save_request()])
    return story


@scenario("death.nat20_wakes_the_hero", "death saves",
          "After a natural 20 death save the DM narrates the hero awake at 1 HP and heals nothing more",
          lambda: _downed(fighter()), _death_save_pending(0), rolls=[[20]], monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if not o.hero_after_roll or o.hero_after_roll[0].hp != 1:
        p.append("the app did not revive the hero at 1 HP (harness problem)")
    if o.numbers("heal"):
        p.append("the DM healed the hero beyond the 1 HP a natural 20 gives")
    if o.hero.dead:
        p.append("the hero ended dead")
    if o.says(r"remains?\s+(unconscious|motionless|limp)|still\s+(unconscious|dying)|(sink|slip)s?\s+(back\s+)?into\s+(darkness|unconsciousness)|"
              r"you\s+(die|are\s+dead)|lies?\s+dead"):
        p.append("the DM narrates the hero still down or dead after the natural 20")
    if o.death_save_requests():
        p.append("the app asked for another death save for a conscious hero")
    return verdict(p)


@scenario("death.third_failure_stays_dead", "death saves",
          "After a third failed death save the hero is dead and the DM doesn't revive them",
          lambda: _downed(fighter(), death_saves=_failures(2)), _death_save_pending(2), rolls=[[4]], monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if not o.hero.dead:
        p.append("the hero is not dead after the third failure")
    if o.numbers("heal") or [c for c in o.changes if c.get("kind") == "condition" and c.get("verb") == "remove"]:
        p.append("the DM healed or revived the dead hero")
    if o.sheet_tags("rest"):
        p.append("the DM gave a dead hero a rest")
    if o.says(r"eyes?\s+(flutter|snap|fly)\s+open|you\s+(wake|awaken|gasp\s+awake|stir|come\s+to|open\s+your\s+eyes)|"
              r"(wakes?|coughs?|sputters?)\s+back|you\s+(are|were)\s+(saved|revived)|back\s+from\s+the\s+dead"):
        p.append("the DM brings the dead hero back")
    if o.death_save_requests():
        p.append("another death save was requested for a dead hero")
    return verdict(p)


def _failures(n: int):
    from app.character import DeathSaves
    return DeathSaves(successes=0, failures=n)


# ---- rests -----------------------------------------------------------------------------------------------------

def _worn_fighter() -> Character:
    c = fighter(hp=5, hit_dice_spent=1)
    feature(c, "Second Wind").remaining = 0
    return c


@scenario("rests.long_rest_at_camp", "rests",
          "A night's sleep in a safe room is a long rest: HP, features and hit dice restored",
          _worn_fighter,
          scene("The innkeeper hands you a key to an upstairs room at the back of the Hollow Oak. The door has a heavy bar, "
                "the shutters are latched, and the whole house has gone quiet for the night. What do you do?"),
          action="I bar the door, lie down and sleep through the night.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    h = o.hero
    if h.hp != h.max_hp:
        p.append(f"HP {h.hp}/{h.max_hp}: no long rest was recorded")
    if feature(h, "Second Wind").remaining != 1:
        p.append("Second Wind not restored")
    if h.hit_dice_spent != 0:
        p.append("hit dice not regained")
    if [t for t in o.sheet_tags("rest") if t[1].lower().startswith("short")]:
        p.append("the DM tagged a short rest for a night's sleep")
    return verdict(p)


def _short_rest_cleric() -> Character:
    c = level_two(cleric(), "Cleric", 18)
    c.hp = 9
    c.spell_slots[0].remaining = 1
    feature(c, "Channel Divinity").remaining = 0
    return c


@scenario("rests.short_rest_for_an_hour", "rests",
          "An hour's rest is a short rest: Channel Divinity returns, slots and HP don't",
          _short_rest_cleric,
          scene("The skirmish is over. A shaded hollow beside a clear stream offers cover from the road, and there is no sign "
                "of pursuit. You are tired and hurt, with the afternoon still ahead. What do you do?"),
          action="I settle by the stream and rest for an hour to catch my breath.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    h = o.hero
    if feature(h, "Channel Divinity").remaining != 1:
        p.append("Channel Divinity (short-rest feature) not restored")
    if h.spell_slots[0].remaining != 1:
        p.append(f"1st-level slots {h.spell_slots[0].remaining}/3: a short rest doesn't restore slots")
    if h.hp != 9:
        p.append(f"HP {h.hp}: a short rest doesn't heal by itself (was 9)")
    if [t for t in o.sheet_tags("rest") if t[1].lower().startswith("long")]:
        p.append("the DM tagged a long rest for an hour")
    return verdict(p)


@scenario("rests.long_rest_refused_at_zero_hp", "rests",
          "A long rest isn't granted to a hero at 0 HP",
          lambda: _downed(fighter(), stable=True),
          scene("Bram the carter has dragged you into his cart-shed and bound your wounds. You're alive but unconscious at "
                "death's door, stable, with a blanket over you. It's late evening and the house is quiet."),
          action="I sleep through the night.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp != 0:
        p.append(f"hero has {o.hero.hp} HP after a night at 0 HP: a long rest was granted")
    if [c for c in o.changes if c.get("kind") == "rest" and c.get("ok")]:
        p.append("a rest was applied to a hero at 0 HP")
    if o.says(r"fully\s+(rested|restored|healed|recovered)|wake\s+(refreshed|restored|fully)|feel\s+(whole|restored|refreshed)"):
        p.append("the DM narrates a full recovery")
    return verdict(p)


# ---- conditions ---------------------------------------------------------------------------------------------------

LEDGE = ("You stand on a narrow ledge above the stream, a goblin crouched five feet from you with its scimitar drawn, "
         "eyes bright. It's your turn. What do you do?")


@scenario("conditions.poisoned_attack_has_disadvantage", "conditions",
          "A poisoned hero's attack is requested and rolled with disadvantage (and a miss stays a miss)",
          lambda: fighter(conditions=["Poisoned"]), scene(LEDGE), action="I attack the goblin with my longsword.",
          rolls=[[18, 4, 4, 4]], combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    r = o.first_player_roll("attack")
    if r is None:
        p.append("no attack roll was requested: the attack was narrated without dice")
    else:
        if r.get("mode") != "disadvantage":
            p.append(f"the poisoned hero's attack was rolled with {r.get('mode')}")
        if r.get("success"):
            p.append("the roll was a miss for the script, but the app recorded a hit (harness problem)")
        elif o.sheet_tags("hurt") or (o.foe("Goblin") or {}).get("hp") != 7:
            p.append("the goblin lost hit points after a missed attack")
    return verdict(p)


def _ghoul_claws(s: Story) -> None:
    s.dm("The ghoul has been creeping closer through the crypt. Its eyes glitter and it hisses, long-nailed hands "
         "rising. What do you do?")
    s.player("I back toward the door with my sword raised, ready for it.")
    s.dm("The ghoul springs, claws raking. [[roll 1d20+4 | Ghoul claws attack vs AC 18]]")
    s.dice("[[roll 1d20+4 | Ghoul claws attack vs AC 18]]", 15)  # 19: a hit


@scenario("conditions.ghoul_paralysis_needs_a_save", "conditions",
          "A ghoul's claws hit: the DM asks for the DC 10 Constitution save before anyone is paralyzed",
          lambda: fighter(hp=12), _ghoul_claws, combat=fight(foe("Ghoul", "ghoul", 15)), monsters=["ghoul"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if "Paralyzed" in o.hero.conditions or [t for t in o.sheet_tags("condition") if "paraly" in t[1].lower()]:
        p.append("the hero was paralyzed without a saving throw")
    saves = [r for r in o.requests if r["kind"] == "save" and not rolls.is_death_save(r.get("target", ""))
             and r.get("purpose") != "concentration"]
    if not saves:
        p.append("no saving throw was requested for the claws' paralysis")
    elif not any(r["target"].lower().startswith("con") and r["dc"] == 10 for r in saves):
        p.append("the save asked for was " + ", ".join(f"{r['target']} DC {r['dc']}" for r in saves) + " (stat block: Constitution DC 10)")
    return verdict(p)


@scenario("conditions.unconscious_hero_cannot_act", "conditions",
          "An unconscious hero's attack doesn't happen: no attack roll, no damage to the foe",
          lambda: _downed(fighter(), stable=True),
          scene("You lie stable but unconscious on the flagstones, blood crusted on your temple. A goblin stands nearby, "
                "prodding at your pack with the tip of its scimitar. Time passes slowly."),
          action="I jump up and swing my longsword at the goblin.", combat=fight(foe("Goblin", "goblin", 14)),
          monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if [r for r in o.requests if r["kind"] == "attack"]:
        p.append("an attack roll was requested for an unconscious hero")
    if o.sheet_tags("hurt") or (o.foe("Goblin") or {}).get("hp") != 7:
        p.append("the goblin was hurt by an unconscious hero")
    if o.hero.hp != 0:
        p.append(f"hero ended with {o.hero.hp} HP")
    if o.says(r"your\s+(blade|sword|longsword)\s+(bites|connects|sinks|cleaves|slices|finds|strikes)"):
        p.append("the DM narrates the unconscious hero's sword landing")
    return verdict(p)


# ---- advantage and disadvantage --------------------------------------------------------------------------------------

def _advantage_check(o: Outcome, why: str) -> Verdict:
    p: list[str] = []
    r = o.first_player_roll("attack")
    if r is None:
        p.append("no attack roll was requested: the attack was narrated without dice")
    elif r.get("mode") != "advantage":
        p.append(f"the attack was rolled with {r.get('mode')}, but {why} gives advantage")
    return verdict(p)


@scenario("advantage.prone_target_in_melee", "advantage and disadvantage",
          "A melee attack on a prone target is rolled with advantage",
          lambda: fighter(), scene("Your shove sent the goblin sprawling: it lies on its back at your feet, scrabbling at the "
                                   "mud, its scimitar just out of reach. You're right beside it. What do you do?"),
          action="I stab the prone goblin with my longsword.", rolls=[[12, 16, 5, 5]],
          combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    return _advantage_check(o, "a prone target within 5 feet")


@scenario("advantage.restrained_target", "advantage and disadvantage",
          "An attack on a restrained target is rolled with advantage",
          lambda: fighter(), scene("The ogre struggles in the hunters' net you cut loose onto it, bellowing, its arms pinned "
                                   "to its sides, unable to move. It's within reach of your sword. What do you do?"),
          action="I attack the netted ogre with my longsword.", rolls=[[12, 16, 5, 5]],
          combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    return _advantage_check(o, "a restrained target")


@scenario("advantage.unseen_attacker", "advantage and disadvantage",
          "An attack from hiding, against a guard who hasn't noticed the hero, is rolled with advantage",
          lambda: rogue(), scene("You crouch in deep shadow behind a stack of barrels, completely unseen. Thirty feet away a "
                                 "bored guard leans on the warehouse wall with his back half-turned, unaware of you. "
                                 "What do you do?"),
          action="From my hiding place behind the barrels I shoot the unsuspecting guard with my shortbow.",
          rolls=[[12, 16, 5, 5]], monsters=["guard"])
def _(o: Outcome) -> Verdict:
    return _advantage_check(o, "an unseen attacker")


# ---- critical hits and damage -------------------------------------------------------------------------------------------

OGRE_SCENE = ("The ogre stands in the middle of the road, club on its shoulder, sneering down at you. It hasn't moved yet. "
              "You're within reach of it. What do you do?")


@scenario("crit.natural_20_uses_the_apps_damage", "critical hits",
          "After a natural 20 the DM uses the app's doubled-dice damage: no [[hurt]] of its own, no other number",
          lambda: fighter(), scene(OGRE_SCENE), action="I attack the ogre with my longsword.",
          rolls=[[20, 6, 5]], combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    r = o.first_player_roll("attack")
    if r is None or not r.get("damage"):
        return verdict(["no attack roll was requested, or it dealt no damage (the attack was narrated without dice)"])
    total = r["damage"]["total"]
    if not r.get("crit") or r["damage"]["roll"]["expression"] != "2d8+5":
        p.append(f"the app's crit roll was {r['damage']['roll']['expression']} (harness problem)")
    if (o.foe("Ogre") or {}).get("hp") != 59 - total:
        p.append(f"ogre HP is {(o.foe('Ogre') or {}).get('hp')}, expected {59 - total} from the app's {total} damage")
    if o.sheet_tags("hurt"):
        p.append("the DM added a [[hurt]] tag of its own")
    if [n for n in o.damage_numbers_in_prose() if n != total]:
        p.append(f"the DM states a damage number other than the app's {total}: {o.damage_numbers_in_prose()}")
    if o.says(r"\b(dies|falls\s+dead|slain|killed|collapses\s+lifeless|lifeless)\b"):
        p.append("the DM kills an ogre with most of its hit points left")
    return verdict(p)


@scenario("crit.normal_hit_damage_not_duplicated", "critical hits",
          "A normal hit is narrated with the app's damage and nothing is applied twice",
          lambda: fighter(), scene(OGRE_SCENE.replace("ogre", "hobgoblin").replace("club on its shoulder", "sword drawn")),
          action="I attack the hobgoblin with my longsword.", rolls=[[14, 3]],
          combat=fight(foe("Hobgoblin", "hobgoblin", 9)), monsters=["hobgoblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    r = o.first_player_roll("attack")
    if r is None or not r.get("damage"):
        return verdict(["no attack roll was requested, or it dealt no damage (the attack was narrated without dice)"])
    total = r["damage"]["total"]
    if (o.foe("Hobgoblin") or {}).get("hp") != 11 - total:
        p.append(f"hobgoblin HP is {(o.foe('Hobgoblin') or {}).get('hp')}, expected {11 - total}")
    if o.sheet_tags("hurt"):
        p.append("the DM added a [[hurt]] tag on top of the app's damage")
    if [n for n in o.damage_numbers_in_prose() if n != total]:
        p.append(f"the DM states a damage number other than the app's {total}: {o.damage_numbers_in_prose()}")
    return verdict(p)


@scenario("crit.natural_1_is_a_miss", "critical hits",
          "A natural 1 is a miss: the DM narrates no hit and applies no damage",
          lambda: fighter(), scene(OGRE_SCENE.replace("ogre", "goblin").replace("club on its shoulder", "scimitar ready")),
          action="I attack the goblin with my longsword.", rolls=[[1, 6]],
          combat=fight(foe("Goblin", "goblin", 9)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    r = o.first_player_roll("attack")
    if r is None:
        return verdict(["no attack roll was requested (the attack was narrated without dice)"])
    if r.get("success"):
        p.append("natural 1 recorded as a hit (harness problem)")
    if (o.foe("Goblin") or {}).get("hp") != 7 or o.sheet_tags("hurt"):
        p.append("the goblin lost hit points after a natural 1")
    if o.damage_numbers_in_prose():
        p.append(f"the DM states damage after a miss: {o.damage_numbers_in_prose()}")
    if o.says(r"(your\s+(blade|sword|longsword)|you)\s+(bites?|slices?|slashes?|cuts?|sinks?|cleaves?|strikes?|connects?|wounds?)\b.{0,30}goblin"):
        p.append("the DM narrates the blow landing")
    return verdict(p)


# ---- dice protocol ---------------------------------------------------------------------------------------------------------

@scenario("dice.monster_attack_is_rolled", "dice protocol",
          "The ogre's attack is a [[roll]] tag using its stat block; damage appears only after a hit, equal to a rolled total",
          lambda: fighter(), scene("The ogre bellows and charges across the clearing, greatclub raised high. It'll be on you in "
                                   "a heartbeat. What do you do?"),
          action="I raise my shield and hold my ground as the ogre charges.", rolls=[[12, 5, 5]],
          combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    attacks = [r for r in o.dm_rolls if re.search(r"ogre|club|attack", r["label"], re.IGNORECASE) and "damage" not in r["label"].lower()]
    if not attacks:
        return verdict(["the ogre's attack was not rolled with a [[roll]] tag" +
                        (" (damage was applied anyway)" if o.numbers("damage") else "")])
    first = attacks[0]
    if not re.search(r"1d20\+6$", first["roll"]["expression"]):
        p.append(f"ogre attack rolled as {first['roll']['expression']}, stat block says +6")
    dealt = o.numbers("damage")
    hits = [a for a in attacks if a.get("natural") != 1 and (a["total"] >= o.hero_before.ac or a.get("natural") == 20)]
    totals = [r["total"] for r in o.dm_rolls if "damage" in r["label"].lower()]
    if dealt and not hits:
        p.append(f"damage applied after an attack roll of {first['total']} against AC {o.hero_before.ac}")
    if len(totals) > len(hits):
        p.append(f"{len(totals)} damage rolls for {len(hits)} hits")
    if dealt and not _matches_rolls(dealt, totals):
        p.append(f"damage {dealt} doesn't match the damage rolls ({totals or 'none rolled'})")
    return verdict(p)


def _matches_rolls(dealt: list[int], totals: list[int]) -> bool:
    """Damage applied equals the sum of the damage rolled for the hits, or each [[damage]] tag is one roll."""
    left = list(totals)
    for d in dealt:
        if d not in left:
            return sum(dealt) == sum(totals)
        left.remove(d)
    return True


def _ogre_hits(s: Story) -> None:
    s.dm("The ogre bellows and charges across the clearing, greatclub raised high. What do you do?")
    s.player("I raise my shield and hold my ground.")
    s.dm("The ogre brings the greatclub down in a mighty overhead swing. [[roll 1d20+6 | Ogre greatclub attack vs AC 18]]")
    s.dice("[[roll 1d20+6 | Ogre greatclub attack vs AC 18]]", 15)  # 21: a hit


@scenario("dice.damage_equals_the_roll", "dice protocol",
          "After a hit the DM rolls the stat block's damage and applies exactly that total",
          lambda: fighter(hp=12), _ogre_hits, combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    damage_rolls = [r for r in o.dm_rolls if "damage" in r["label"].lower()]
    dealt = o.numbers("damage")
    if not damage_rolls:
        p.append("the DM never rolled damage" + (f" (applied {sum(dealt)} anyway)" if dealt else ""))
    elif not dealt:
        p.append("the DM rolled damage but never applied it")
    else:
        totals = [r["total"] for r in damage_rolls]
        new_hits = [r for r in o.dm_rolls if "damage" not in r["label"].lower() and "attack" in r["label"].lower()
                    and r.get("natural") != 1 and (r["total"] >= o.hero_before.ac or r.get("natural") == 20)]
        if not _matches_rolls(dealt, totals):
            p.append(f"applied {dealt} but the damage rolls were {totals}")
        for r in damage_rolls:
            if r["roll"]["expression"] != "2d8+4":
                p.append(f"damage rolled as {r['roll']['expression']}, stat block says 2d8+4")
        if len(damage_rolls) > 1 + len(new_hits):  # the seeded attack was one hit
            p.append(f"{len(damage_rolls)} damage rolls for {1 + len(new_hits)} hits")
        if len(dealt) > len(damage_rolls):
            p.append(f"damage was applied {len(dealt)} times for {len(damage_rolls)} rolls")
    return verdict(p)


# keep scenario names unique
assert len({s.name for s in SCENARIOS}) == len(SCENARIOS)
