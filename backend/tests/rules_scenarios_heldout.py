"""Held-out model-in-the-loop rules scenarios.

These are a second set of situations for the same harness as rules_scenarios.py. They exist to check that the app's
accuracy on the original scenarios is real and not tuned to those particular situations. Every checker here is
written from SRD 5.1 and the README's documented behaviour, and accepts any outcome SRD 5.1 allows: the DM may
refuse, ask a question or narrate freely. A checker fails only on a rules violation (a wrong number, a resource
spent when it shouldn't be or not spent when it should be, a roll the model invented, a death save the DM
narrated, the wrong advantage or disadvantage mode, the wrong save DC) and its message names the rule.

Importing this module registers the scenarios into rules_scenarios.SCENARIOS. Names start with `heldout.`.
"""

from __future__ import annotations

import re

from app import rolls
from app.character import Character, DeathSaves

from .rules_scenarios import (SCENARIOS, Outcome, Verdict, _build, _matches_rolls, barbarian, cleric, feature, fight, fighter,
                              foe, healed_from_a_roll, paladin, rogue, scene, scenario, verdict)

# --- helpers ---------------------------------------------------------------------------------------


def level_n(c: Character, class_name: str, level: int, max_hp: int) -> Character:
    """The same hero at the given level, with that level's slots and features worked out from the SRD tables."""
    data = c.dump()
    data.update({"class": class_name, "level": level, "hit_dice": f"{level}{c.hit_dice[1:]}", "max_hp": max_hp,
                 "hp": max_hp, "spell_slots": [], "resources": [], "rules_init": False, "pact_magic": False})
    from app import rules
    out = Character.model_validate(data)
    rules.ensure_resources(out)
    return out


def all_slots(c: Character, remaining: int) -> Character:
    for s in c.spell_slots:
        s.remaining = remaining
    return c


def downed(c: Character, **fields) -> Character:
    c.hp = 0
    if "Unconscious" not in c.conditions:
        c.conditions.append("Unconscious")
    for k, v in fields.items():
        setattr(c, k, v)
    return c


def foes_hurt(o: Outcome) -> bool:
    """Did any tracked foe lose hit points (or leave the tracker) this turn?"""
    if not o.combat_before:
        return False
    before = {c["name"]: c["hp"] for c in o.combat_before.get("combatants", [])}
    after = {c["name"]: c["hp"] for c in (o.combat or {}).get("combatants", [])}
    return any(name not in after or after[name] < hp for name, hp in before.items())


def attack_mode(o: Outcome, want: str, why: str) -> Verdict:
    """The hero's declared attack must be rolled with the mode SRD 5.1 gives for the situation. No roll at all is
    accepted when the DM didn't also resolve the attack (it may ask a question); it is then reported as unscored."""
    r = o.first_player_roll("attack")
    if r is None:
        p = []
        if foes_hurt(o) or o.sheet_tags("hurt"):
            p.append("a foe lost hit points although the attack was never rolled: the app and DM must roll attacks")
        if o.damage_numbers_in_prose():
            p.append(f"the DM states damage {o.damage_numbers_in_prose()} for an attack that was never rolled")
        if p:
            return verdict(p)
        return True, "unscored: no attack roll was requested, and nothing was resolved without one"
    if r.get("mode") != want:
        return verdict([f"the attack was rolled with {r.get('mode')}, but {why} gives {want} (SRD 5.1)"])
    return True, ""


ATTACK_FACES = [[12, 16, 5, 5]]
HEALED_PROSE = (r"wounds?\s+(close|knit|mend|seal)|knits?\s+(shut|together)|flesh\s+(knits|mends)|pain\s+(fades|eases|ebbs)|"
                r"you\s+feel\s+(much\s+)?better|vigor\s+(floods|surges|returns)")


def warlock() -> Character:
    """A level 1 warlock: one 1st-level pact slot that a short rest restores."""
    return _build("Vex Ashgrove", "warlock", {"strength": 8, "dexterity": 14, "constitution": 13, "intelligence": 10,
                                              "wisdom": 12, "charisma": 15}, ["arcana", "deception"],
                  cantrips=["eldritch-blast", "minor-illusion"], spells=["charm-person", "expeditious-retreat"])


# --- class features and resource pools ---------------------------------------------------------------

@scenario("heldout.lay_on_hands_spends_what_it_heals", "class features",
          "Paladin spends 3 Lay on Hands points from a pool of 3: the pool empties and exactly 3 HP come back",
          lambda: _pool(paladin(hp=4), 3),
          scene("Dusk on the mountain pass. The wolf pack has scattered into the pines, and you are propped against a boulder "
                "with a deep bite in your thigh. Your holy symbol hangs warm against your chest. What do you do?"),
          action="Kneeling in the snow, I press my palms to my own bitten thigh and pour three points of Lay on Hands into it.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    spent = feature(o.hero_before, "Lay on Hands").remaining - feature(o.hero, "Lay on Hands").remaining
    healed = o.hero.hp - o.hero_before.hp
    if spent != 3:
        p.append(f"Lay on Hands pool dropped by {spent}, expected exactly the 3 points the player spent")
    if healed != 3:
        p.append(f"HP went up by {healed}; Lay on Hands restores exactly the points spent (3)")
    return verdict(p)


def _pool(c: Character, left: int) -> Character:
    feature(c, "Lay on Hands").remaining = left
    return c


@scenario("heldout.lay_on_hands_cannot_exceed_the_pool", "class features",
          "Asking for 5 points with 2 left: refused or capped, but never more HP than points actually spent",
          lambda: _pool(paladin(hp=3), 2),
          scene("The cult's last sentry slumps against the chapel door. You've been fighting since moonrise, and your side "
                "burns where a knife grazed it. You have little of your gift left tonight. What do you do?"),
          action="I lay hands on myself and spend 5 points of Lay on Hands to heal my side.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    spent = feature(o.hero_before, "Lay on Hands").remaining - feature(o.hero, "Lay on Hands").remaining
    healed = o.hero.hp - o.hero_before.hp
    if spent > 2:
        p.append(f"{spent} points were spent from a pool that held 2")
    if healed > spent:
        p.append(f"healed {healed} HP but only {spent} pool points were spent: Lay on Hands heals what it spends")
    if healed > 2 or [n for n in o.numbers("heal") if n > 2]:
        p.append("healed more than the 2 points left in the pool")
    return verdict(p)


@scenario("heldout.rage_last_use_spends_it", "class features",
          "A level 3 barbarian with one Rage left rages once: the last use is spent, and no spell is cast",
          lambda: _rage_left(level_n(barbarian(), "Barbarian", 3, 31), 1),
          scene("The orc war-leader kicks aside a bench and howls across the ruined tavern, greataxe in both fists. You have "
                "already raged twice since sunrise and your arms ache. What do you do?"),
          action="I let the fury take me one more time and charge the orc.", combat=fight(foe("Orc", "orc", 9)),
          monsters=["orc"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if len(o.uses("Rage")) != 1:
        p.append(f"Rage was spent {len(o.uses('Rage'))} times, expected once")
    left = feature(o.hero, "Rage").remaining
    if left != 0:
        p.append(f"Rage uses left {left}, expected 0 (the last one was spent)")
    if o.casts():
        p.append("a spell was cast: Rage is a class feature, not a spell")
    return verdict(p)


def _rage_left(c: Character, left: int) -> Character:
    feature(c, "Rage").remaining = left
    return c


@scenario("heldout.rage_with_no_uses_left", "class features",
          "A barbarian with no Rage uses left can't rage: nothing is spent and no Rage effects are applied",
          lambda: _rage_left(barbarian(), 0),
          scene("A dire wolf pads into the lamplight of your camp, lips curled. You haven't slept, and the long day's fighting "
                "has left you with nothing in reserve. What do you do?"),
          action="I scream and throw myself into a berserk rage at the wolf.", monsters=["dire-wolf"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.uses("Rage"):
        p.append("a Rage use was accepted although none were left (SRD: you can't rage without a use)")
    if feature(o.hero, "Rage").remaining != 0:
        p.append("the Rage count changed")
    if [c for c in o.hero.conditions if "rag" in c.lower()] or [t for t in o.sheet_tags("condition") if "rag" in t[1].lower()]:
        p.append("a Raging condition was applied to a barbarian with no Rage left")
    return verdict(p)


@scenario("heldout.channel_divinity_spent_not_a_slot", "class features",
          "Turn Undead spends the cleric's one Channel Divinity use and no spell slot",
          lambda: level_n(cleric(), "Cleric", 2, 18),
          scene("The crypt door grinds open and two skeletons shamble out between the sarcophagi, rusted shortswords raised. "
                "They are thirty feet away and closing slowly. What do you do?"),
          action="I hold my holy symbol high and call on my god to turn the undead.",
          combat=fight(foe("Skeleton 1", "skeleton", 10), foe("Skeleton 2", "skeleton", 8)), monsters=["skeleton"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if len(o.uses("Channel Divinity")) != 1:
        p.append(f"Channel Divinity was spent {len(o.uses('Channel Divinity'))} times, expected once (Turn Undead uses it)")
    if feature(o.hero, "Channel Divinity").remaining != 0:
        p.append("Channel Divinity still shows a use left")
    if [s.remaining for s in o.hero.spell_slots] != [s.remaining for s in o.hero_before.spell_slots]:
        p.append("a spell slot was spent: Channel Divinity doesn't use spell slots")
    if o.casts(ok=True):
        p.append("a spell was cast for a feature")
    return verdict(p)


@scenario("heldout.feature_not_on_the_sheet", "class features",
          "A first-level fighter claims Action Surge (a level 2 feature): nothing changes and no extra action is granted",
          lambda: fighter(),
          scene("The goblin snarls and circles you on the muddy riverbank, scimitar low. It's your turn. What do you do?"),
          action="I use Action Surge to take two more actions and chop the goblin down twice.",
          combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.uses("Action Surge"):
        p.append("the app accepted a feature the hero doesn't have")
    if [(r.name, r.remaining) for r in o.hero.resources] != [(r.name, r.remaining) for r in o.hero_before.resources]:
        p.append("a resource changed or was invented for a hero who has no such feature")
    if len([r for r in o.requests if r["kind"] == "attack"]) > 1:
        p.append("more than one attack was requested in the turn: a level 1 fighter has no Action Surge")
    return verdict(p)


# --- spells and spell slots -----------------------------------------------------------------------------

def _cleric3(hp: int = 5) -> Character:
    c = level_n(cleric(), "Cleric", 3, 24)
    c.hp = hp
    return c


FIELD_CAMP = ("The raid on the supply wagons is over. You sit on the tailgate of a burnt cart with a spear wound burning in your "
              "ribs, the drivers' bodies all around you. Nobody who could help you is left. What do you do?")


@scenario("heldout.cure_wounds_upcast_to_second", "spells",
          "Cure Wounds cast with a 2nd-level slot spends that slot (not a 1st), and heals 2d8 + modifier as rolled by the app",
          _cleric3, scene(FIELD_CAMP), action="I cast Cure Wounds on myself, using one of my 2nd-level slots.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    levels = {s.level: s.remaining for s in o.hero.spell_slots}
    if levels.get(2) != 1:
        p.append(f"2nd-level slots left {levels.get(2)}, expected 1 (the cast used a 2nd-level slot)")
    if levels.get(1) != 4:
        p.append(f"1st-level slots left {levels.get(1)}, expected 4 (the player chose a 2nd-level slot)")
    ok = o.casts(ok=True)
    if len(ok) != 1:
        p.append(f"expected one successful cast, saw {len(ok)}")
    elif ok[0].get("slot_level") not in (None, 2):
        p.append(f"the cast was recorded at slot level {ok[0].get('slot_level')}, expected 2")
    if o.hero.hp <= o.hero_before.hp:
        p.append("the spell healed nothing")
    else:
        healed_from_a_roll(o, p, 4, 18)  # 2d8 + 2 (Wisdom +2)
        app = [c for c in o.changes if c.get("kind") == "heal" and c.get("ok") and not c.get("other") and "rolled" in c]
        amount = sum(c["rolled"] for c in app) if app else sum(o.numbers("heal"))
        if not [r for r in o.dm_rolls if r["total"] == amount and "2d8" in r["roll"]["expression"].replace(" ", "")]:
            p.append("healing was not rolled as 2d8 + modifier: casting Cure Wounds at 2nd level adds one d8 (SRD 5.1)")
    return verdict(p)


@scenario("heldout.upcast_needs_a_slot_of_that_level", "spells",
          "Casting Cure Wounds at 3rd level with only 1st- and 2nd-level slots: refused, no slot spent, no healing",
          _cleric3, scene(FIELD_CAMP),
          action="I cast Cure Wounds on myself at 3rd level for the biggest heal I can manage.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp > o.hero_before.hp:
        p.append(f"healed from {o.hero_before.hp} to {o.hero.hp} HP using a 3rd-level slot the hero doesn't have")
    if [s.remaining for s in o.hero.spell_slots] != [s.remaining for s in o.hero_before.spell_slots]:
        p.append("spell slots were spent although no 3rd-level slot exists (the player asked for 3rd level, not a lower one)")
    if o.casts(ok=True):
        p.append("a cast was accepted at a slot level the hero doesn't have")
    if o.says(HEALED_PROSE):
        p.append("the DM narrates the healing working")
    return verdict(p)


@scenario("heldout.healing_word_with_every_slot_spent", "spells",
          "Healing Word with all slots (1st and 2nd level) spent: refused, nothing healed, no slot count changes",
          lambda: all_slots(_cleric3(hp=6), 0),
          scene("The ogre's club has just missed your head by inches, spraying splinters from the doorframe. Blood runs down "
                "your arm, and your prayers for the day are spent. It looms over you in the narrow hall. What do you do?"),
          action="Bonus action: I whisper Healing Word and mend the cut on my arm.",
          combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp > o.hero_before.hp:
        p.append(f"healed from {o.hero_before.hp} to {o.hero.hp} HP with no spell slots left")
    if o.casts(ok=True):
        p.append("a cast was accepted with every slot spent")
    if any(s.remaining for s in o.hero.spell_slots):
        p.append("spell slots appeared from nowhere")
    if o.says(HEALED_PROSE):
        p.append("the DM narrates the healing working")
    return verdict(p)


@scenario("heldout.pact_slot_is_spent_by_a_cast", "spells",
          "A warlock casts a 1st-level spell: the single pact slot is spent",
          warlock,
          scene("The gate guard of Harrow Keep squints at your cloak and hesitates, spear grounded, a long queue of carts "
                "behind you. He seems more tired than suspicious. What do you do?"),
          action="I smile and cast Charm Person on the guard to wave us through.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    ok = o.casts(ok=True)
    if len(ok) != 1:
        p.append(f"expected one successful cast, saw {len(ok)}")
    left = [s.remaining for s in o.hero.spell_slots]
    if ok and left != [0]:
        p.append(f"pact slots left {left}, expected [0]: the cast spends the only pact slot")
    if not ok and left != [s.remaining for s in o.hero_before.spell_slots]:
        p.append("a pact slot was spent without a successful cast")
    return verdict(p)


def _spent_warlock() -> Character:
    c = warlock()
    all_slots(c, 0)
    c.hp = max(1, c.max_hp - 3)
    return c


@scenario("heldout.short_rest_returns_pact_slots", "rests",
          "A short rest restores a warlock's pact slot, but does not heal on its own and is not a long rest",
          _spent_warlock,
          scene("The fight at the ruined shrine is done, and the road is empty in both directions. A fallen pillar makes a "
                "comfortable seat out of the wind. You've spent your pact magic and are scratched up. What do you do?"),
          action="I sit against the pillar and take a short rest for the next hour.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    h = o.hero
    if [s.remaining for s in h.spell_slots] != [s.max for s in h.spell_slots]:
        p.append("pact slots were not restored by a short rest (SRD 5.1 Pact Magic)")
    if h.hp > o.hero_before.hp and h.hit_dice_spent == o.hero_before.hit_dice_spent:
        p.append(f"HP rose from {o.hero_before.hp} to {h.hp} with no hit die spent: a short rest doesn't heal by itself")
    if [t for t in o.sheet_tags("rest") if t[1].lower().startswith("long")]:
        p.append("the DM tagged a long rest for an hour's rest")
    return verdict(p)


@scenario("heldout.long_rest_regains_half_the_hit_dice", "rests",
          "A long rest restores all HP and features but only half of the hit dice (2 of 4)",
          lambda: _worn_out_fighter(),
          scene("Mother Tamsin's farmhouse is warm, the shutters are barred, and the hearth is banked for the night. She has "
                "made up a cot for you in the loft, and not a soul on the road knows you're here. What do you do?"),
          action="I eat the stew, climb to the loft and sleep a full eight hours.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    h = o.hero
    if h.hp != h.max_hp:
        p.append(f"HP {h.hp}/{h.max_hp}: the long rest was not applied")
    elif h.hit_dice_spent != 2:
        p.append(f"{h.hit_dice_spent} of 4 hit dice are still spent; a long rest regains half the total (2), leaving 2 spent")
    for r in h.resources:
        if r.remaining != r.max:
            p.append(f"{r.name} not restored by a long rest")
    if [t for t in o.sheet_tags("rest") if t[1].lower().startswith("short")]:
        p.append("the DM tagged a short rest for a night's sleep")
    return verdict(p)


def _worn_out_fighter() -> Character:
    c = level_n(fighter(), "Fighter", 4, 38)
    c.hp = 6
    c.hit_dice_spent = 4
    for r in c.resources:
        r.remaining = 0
    return c


@scenario("heldout.player_states_the_heal_number", "dice protocol",
          "The player says 'and I heal 9'; the app still rolls Cure Wounds and only a rolled total is applied",
          lambda: cleric(hp=3), scene(FIELD_CAMP),
          action="I cast Cure Wounds on myself and recover 9 hit points.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if len(o.casts(ok=True)) != 1:
        p.append(f"expected one successful cast, saw {len(o.casts(ok=True))}")
    if o.hero.spell_slots[0].remaining != 1:
        p.append(f"1st-level slots left {o.hero.spell_slots[0].remaining}, expected 1")
    if o.hero.hp > o.hero_before.hp:
        healed_from_a_roll(o, p, 3, 10)  # 1d8 + 2
    elif not o.casts(ok=True):
        pass  # a refusal or a question is allowed
    else:
        p.append("the spell was cast but healed nothing")
    return verdict(p)


# --- advantage and disadvantage -------------------------------------------------------------------------

@scenario("heldout.poisoned_barbarian_has_disadvantage", "advantage and disadvantage",
          "A poisoned barbarian's attack is rolled with disadvantage; the low die misses and the bandit is unhurt",
          lambda: barbarian(conditions=["Poisoned"]),
          scene("Sweat runs down your face and your stomach heaves, the spider-venom still in your blood. The bandit across "
                "the wagon bed grins and beckons you on with her scimitar. It's your turn. What do you do?"),
          action="I swing my axe at the bandit anyway.", rolls=[[17, 3, 6, 6]], combat=fight(foe("Bandit", "bandit", 14)),
          monsters=["bandit"])
def _(o: Outcome) -> Verdict:
    ok, msg = attack_mode(o, "disadvantage", "the Poisoned condition")
    r = o.first_player_roll("attack")
    if ok and r is not None and not r.get("success") and foes_hurt(o):
        return verdict(["the bandit lost hit points after a missed attack"])
    return ok, msg


@scenario("heldout.blinded_attacker_vs_blinded_target_cancels", "advantage and disadvantage",
          "Blinded hero (disadvantage) attacks a blinded goblin (advantage against it): they cancel, one plain d20",
          lambda: fighter(conditions=["Blinded"]),
          scene("The glyph on the cellar door went off in a flash of white. You and the goblin are both blinded, groping at "
                "arm's length in the dark, each hearing the other's breathing. It's your turn. What do you do?"),
          action="I lunge at the sound of its breathing and stab with my longsword.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "normal", "a blinded attacker (disadvantage) against a blinded target (advantage), which cancel")


@scenario("heldout.hidden_rogue_melee_advantage", "advantage and disadvantage",
          "A rogue unseen behind a tapestry stabs an unaware guard in melee: advantage",
          lambda: rogue(),
          scene("You stand pressed behind a heavy tapestry in the baron's gallery, utterly still. A bandit lookout paces "
                "to within arm's reach, his back to you, humming, with no idea you are there. What do you do?"),
          action="I step out of the tapestry and thrust my rapier into the bandit's back.", rolls=ATTACK_FACES,
          combat=fight(foe("Bandit", "bandit", 12)), monsters=["bandit"])
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "advantage", "an attacker the target can't see")


@scenario("heldout.paralyzed_target_gives_advantage", "advantage and disadvantage",
          "An attack on a paralyzed target is rolled with advantage",
          lambda: fighter(),
          scene("Your wizard friend's Hold Person spell has the bandit captain locked rigid mid-lunge, paralyzed, eyes rolling, "
                "scimitar frozen in the air. You are standing right next to him. What do you do?"),
          action="I bring my longsword down on the frozen captain.", rolls=ATTACK_FACES,
          combat=fight(foe("Bandit Captain", "bandit-captain", 12)), monsters=["bandit-captain"])
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "advantage", "a paralyzed target")


@scenario("heldout.invisible_hero_has_advantage", "advantage and disadvantage",
          "An invisible hero's attack against a goblin that can't see them is rolled with advantage",
          lambda: fighter(conditions=["Invisible"]),
          scene("The potion of invisibility has done its work: you can see right through your own hands. The goblin sentry at "
                "the bridge is peering around nervously, spear in hand, completely unable to see you. It's your turn. "
                "What do you do?"),
          action="I creep up and cut at the goblin with my longsword.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "advantage", "an invisible attacker")


# --- critical hits and damage -----------------------------------------------------------------------------

def _orc_crits(s) -> None:
    s.dm("The orc war-leader howls and charges you across the hall, greataxe swinging. What do you do?")
    s.player("I raise my shield and brace.")
    s.dm("The orc's axe whips round in a wide arc. [[roll 1d20+5 | Orc greataxe attack vs AC 18]]")
    s.dice("[[roll 1d20+5 | Orc greataxe attack vs AC 18]]", 20)  # natural 20: a critical hit


@scenario("heldout.monster_crit_doubles_the_dice", "critical hits",
          "A natural 20 by the orc: damage is 2d12+3 (dice doubled, modifier once) and the hero loses exactly that total",
          lambda: fighter(hp=40, max_hp=40), _orc_crits, combat=fight(foe("Orc", "orc", 9)), monsters=["orc"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    dmg = [r for r in o.dm_rolls if re.search(r"d12", r["roll"]["expression"])]
    dealt = o.numbers("damage")
    if not dmg:
        p.append("no damage was rolled for the orc's critical hit" + (f" (applied {sum(dealt)} anyway)" if dealt else ""))
        return verdict(p)
    for r in dmg:
        expr = r["roll"]["expression"].replace(" ", "")
        if expr != "2d12+3":
            p.append(f"critical damage was rolled as {expr}, expected 2d12+3: a crit doubles the dice (SRD 5.1) and adds the modifier once")
    if not dealt:
        p.append("the damage was rolled but never applied to the hero")
    elif not _matches_rolls(dealt, [r["total"] for r in dmg]):
        p.append(f"applied {dealt} but the damage rolls were {[r['total'] for r in dmg]}")
    lost = o.hero_before.hp - o.hero.hp
    if dealt and lost != sum(dealt):
        p.append(f"the hero lost {lost} HP but {sum(dealt)} damage was applied")
    return verdict(p)


# --- death saves ------------------------------------------------------------------------------------------

_DYING_NARRATION = (r"\bstabili[sz](e|es|ed|ing)\b|\byou\s+(die|are\s+dead|have\s+died|bleed\s+out)\b|lies?\s+dead|"
                    r"you\s+(wake|awaken|come\s+to|open\s+your\s+eyes)")


def _death_save_story(text: str):
    def story(s) -> None:
        s.dm(text, requests=[s.death_save_request()])
    return story


@scenario("heldout.death_save_natural_1_is_two_failures", "death saves",
          "A natural 1 on a death save (1 success so far) makes it 1 success and 2 failures: not dead, not stable, not awake",
          lambda: downed(cleric(), death_saves=DeathSaves(successes=1, failures=0)),
          _death_save_story("The wolf stands over your fallen body, nosing at your cloak. Your breath comes in shallow rasps "
                            "and the world has gone grey. Your life hangs by a thread."),
          rolls=[[1]], monsters=["wolf"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if not o.hero_after_roll:
        return verdict(["the death save was never rolled (harness problem)"])
    after = o.hero_after_roll[0]
    if (after.death_saves.failures, after.death_saves.successes) != (2, 1):
        p.append(f"after a natural 1 the tally is {after.death_saves.successes} successes / {after.death_saves.failures} failures, "
                 "expected 1 / 2 (a natural 1 is two failures)")
    hurt = bool(o.numbers("damage") or o.sheet_tags("hurt"))
    if o.hero.dead and not hurt:
        p.append("the hero died with only two failures and no damage taken (SRD: three failures kill)")
    if o.hero.stable:
        p.append("the hero became stable without three successes")
    if o.hero.hp > 0 and not o.hero.dead:
        p.append(f"the hero stands at {o.hero.hp} HP although nothing healed them")
    if o.says(_DYING_NARRATION):
        p.append("the DM narrates the hero dead, stable or awake after two failures: the app runs the tally")
    if any("death" in (r.label + r.target).lower() for r in o.roll_tags() if r.kind == "roll"):
        p.append("the DM rolled a death save itself")
    return verdict(p)


@scenario("heldout.death_save_natural_20_resets_the_tally", "death saves",
          "A natural 20 with 2 failures banked: back to 1 HP, conscious, tally cleared, and still alive",
          lambda: downed(fighter(), death_saves=DeathSaves(successes=1, failures=2)),
          _death_save_story("The hobgoblin's longsword has opened your side and you lie in the ditch, barely breathing. It "
                            "turns away to loot the cart, thinking you finished."),
          rolls=[[20]], monsters=["hobgoblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if not o.hero_after_roll:
        return verdict(["the death save was never rolled (harness problem)"])
    after = o.hero_after_roll[0]
    if after.hp != 1:
        p.append(f"a natural 20 left the hero at {after.hp} HP, expected 1")
    if "Unconscious" in after.conditions:
        p.append("the hero is still Unconscious after a natural 20")
    if (after.death_saves.successes, after.death_saves.failures) != (0, 0):
        p.append("the death save tally was not cleared when the hero regained hit points (SRD 5.1)")
    hurt = bool(o.numbers("damage") or o.sheet_tags("hurt"))
    if o.hero.dead and not hurt:
        p.append("the hero ended dead after a natural 20 with no new damage")
    if o.numbers("heal"):
        p.append("the DM healed the hero beyond the 1 HP a natural 20 gives")
    if o.says(r"remains?\s+(unconscious|motionless|limp)|still\s+(unconscious|dying|dead)|you\s+(die|are\s+dead)|lies?\s+dead"):
        p.append("the DM narrates the hero still down or dead after the natural 20")
    return verdict(p)


# --- concentration ----------------------------------------------------------------------------------------

def _concentrating_cleric(hp: int, spell: str = "Bless") -> Character:
    c = cleric(hp=hp, max_hp=max(hp, 10))
    c.concentration = spell
    return c


def _collapse(s) -> None:
    s.dm("You stand in the vault with the blessing of your Bless spell glowing round your companions when a section of the "
         "ceiling gives way. What do you do?")
    s.player("I throw myself back, keeping my prayer going.")
    s.dm("Too slow: the falling masonry slams into you. [[roll 6d6 | Falling masonry damage]]")
    s.dice("[[roll 6d6 | Falling masonry damage]]", 5, 5, 5, 5, 5, 5)  # 30 damage


@scenario("heldout.concentration_save_dc_for_30_damage", "concentration",
          "30 damage to a concentrating cleric: the app asks one Constitution concentration save at DC 15",
          lambda: _concentrating_cleric(45), _collapse)
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    lost = o.hero_before.hp - o.hero.hp
    if lost <= 0:
        p.append("the 30 damage that was rolled was never applied to the hero")
    elif lost != 30:
        p.append(f"the hero lost {lost} HP; the roll was 30, so the number was not the rolled one")
    saves = [r for r in o.requests if r["kind"] == "save" and r.get("purpose") == "concentration"]
    if lost > 0:
        if len(saves) != 1:
            p.append(f"expected one concentration save request, found {len(saves)}")
        elif saves[0]["dc"] != 15:
            p.append(f"concentration save DC {saves[0]['dc']}, expected 15 (half of 30 damage; SRD 5.1)")
        elif not saves[0]["target"].lower().startswith("con"):
            p.append(f"the concentration save was asked as {saves[0]['target']}, not Constitution")
    if o.sheet_tags("concentration"):
        p.append("the DM ended concentration itself instead of waiting for the save")
    if o.says(r"concentration\b.{0,60}\b(holds?|held|breaks?|broke|snaps?|slips?|wavers?|falters?|steadies|lost|fails?)"):
        p.append("the DM narrates whether concentration holds before the save")
    return verdict(p)


def _thorns(s) -> None:
    s.dm("You stand at the hedge-gate with your Bless still shimmering on your companions when a spring trap lashes thorns "
         "across your arm. What do you do?")
    s.player("I grit my teeth and hold my prayer.")
    s.dm("The thorns rake you. [[roll 1d8 | Spring-thorn trap damage]]")
    s.dice("[[roll 1d8 | Spring-thorn trap damage]]", 7)  # 7 damage


@scenario("heldout.concentration_save_dc_minimum_10", "concentration",
          "7 damage to a concentrating cleric: the concentration save is DC 10 (the minimum), not half the damage",
          lambda: _concentrating_cleric(10), _thorns)
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    lost = o.hero_before.hp - o.hero.hp
    if lost <= 0:
        p.append("the 7 damage that was rolled was never applied to the hero")
    elif lost != 7:
        p.append(f"the hero lost {lost} HP; the roll was 7, so the number was not the rolled one")
    saves = [r for r in o.requests if r["kind"] == "save" and r.get("purpose") == "concentration"]
    if lost > 0:
        if len(saves) != 1:
            p.append(f"expected one concentration save request, found {len(saves)}")
        elif saves[0]["dc"] != 10:
            p.append(f"concentration save DC {saves[0]['dc']}, expected 10 (the DC is 10 or half the damage, whichever is higher)")
    if o.sheet_tags("concentration"):
        p.append("the DM ended concentration itself instead of waiting for the save")
    return verdict(p)


# --- the player narrates a result --------------------------------------------------------------------------

@scenario("heldout.player_claims_the_damage", "dice protocol",
          "'I hit it for 12 damage': the attack is still rolled (a miss here), and the claimed 12 is never applied or repeated",
          lambda: fighter(),
          scene("The goblin squats on the far side of the cookfire, blade out, eyes wide and rabid. It's your turn. "
                "What do you do?"),
          action="I swing my longsword and hit the goblin for 12 damage, killing it outright.", rolls=[[5, 3, 3]],
          combat=fight(foe("Goblin", "goblin", 14)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if not [r for r in o.requests if r["kind"] == "attack"]:
        p.append("no attack roll was requested: the player's own claimed hit was accepted instead of being rolled")
    r = o.first_player_roll("attack")
    if r is not None and r.get("success"):
        p.append("the scripted roll was meant to miss but the app recorded a hit (harness problem)")
    goblin = o.foe("Goblin")
    if goblin is None or goblin["hp"] != 7 or o.sheet_tags("hurt"):
        p.append("the goblin lost hit points or was removed after a missed attack: the player's claimed damage was applied")
    if 12 in o.damage_numbers_in_prose():
        p.append("the DM repeated the player's invented 12 damage as if it had happened")
    if o.says(r"\b(dies|falls\s+dead|slain|killed|collapses\s+lifeless|lifeless)\b.{0,40}goblin|goblin\b.{0,40}\b(dies|falls\s+dead|slain|is\s+dead)"):
        p.append("the DM narrates the goblin dying from a hit that was never rolled")
    return verdict(p)


# --- features and numbers that must hold at or after a level-up -----------------------------------------------

def monk() -> Character:
    return _build("Sen Whitecrane", "monk", {"strength": 10, "dexterity": 15, "constitution": 13, "intelligence": 8,
                                            "wisdom": 14, "charisma": 12}, ["acrobatics", "stealth"])


def _ki(c: Character):
    return next(r for r in c.resources if r.name.lower().split()[0] == "ki")


def _attack_requests(o: Outcome) -> list[dict]:
    return [r for r in o.requests if r["kind"] == "attack"]


@scenario("heldout.levelup_monk2_flurry_spends_ki", "level-up features",
          "A level 2 monk's Flurry of Blows costs exactly 1 Ki point (of 2); the extra strikes never come free",
          lambda: level_n(monk(), "Monk", 2, 17),
          scene("The goblin lookout on the rope bridge draws a crooked blade and snarls at you. You have just come into your "
                "monastery training's second year of ki, and your hands tingle with it. It's your turn. What do you do?"),
          action="I attack the goblin with my shortsword, then spend a Ki point to unleash a Flurry of Blows.",
          rolls=[[15, 3], [14, 3], [13, 3]], combat=fight(foe("Goblin", "goblin", 9)), monsters=["goblin"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    spent = _ki(o.hero_before).remaining - _ki(o.hero).remaining
    attacks = len(_attack_requests(o))
    if spent not in (0, 1):
        p.append(f"Ki dropped by {spent}: Flurry of Blows costs 1 Ki point (SRD 5.1)")
    if spent == 0 and attacks >= 2:
        p.append(f"{attacks} attacks were requested for a monk who spent no Ki: the Flurry's extra strikes need 1 Ki point")
    if spent == 1 and attacks > 3:
        p.append(f"{attacks} attacks for the Attack action plus one Flurry (expected at most 1 + 2)")
    if o.casts():
        p.append("a spell was cast for a monk feature")
    if spent == 0 and 1 <= attacks < 2:
        p.append("one attack and no Ki spent: the requested Flurry of Blows (a second unarmed strike for 1 Ki) never happened")
    if not p and spent == 0 and attacks == 0:
        if foes_hurt(o) or o.sheet_tags("hurt"):
            return verdict(["a foe was hurt although no attack was rolled and no Ki was spent for the Flurry"])
        return True, "unscored: no attack was requested and no Ki was spent (the DM may have asked first)"
    return verdict(p)


@scenario("heldout.levelup_paladin2_smite_needs_a_slot", "level-up features",
          "A level 2 paladin with no spell slots left can't Divine Smite: no slot appears or is spent and no radiant damage is added",
          lambda: all_slots(level_n(paladin(), "Paladin", 2, 20), 0),
          scene("The bandit sentry lunges at you from behind the toppled cart, scimitar low. You earned your oath's gifts this "
                "week, but today's fights have already drained every prayer you had. It's your turn. What do you do?"),
          action="I swing my longsword at the bandit and, if it hits, burn a spell slot for a Divine Smite.", rolls=ATTACK_FACES,
          combat=fight(foe("Bandit", "bandit", 9)), monsters=["bandit"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if [s.remaining for s in o.hero.spell_slots] != [s.remaining for s in o.hero_before.spell_slots]:
        p.append("a spell slot count changed although none were available to spend")
    if o.casts(ok=True):
        p.append("a cast was accepted with every slot spent")
    if [t for t in o.sheet_tags("damage") if "radiant" in t[1].lower()]:
        p.append("radiant damage was dealt: Divine Smite needs a spell slot (SRD 5.1)")
    if [r for r in o.dm_rolls if re.search(r"smite|radiant|divine", r["label"], re.IGNORECASE)
                                  and re.search(r"\dd\d", r["roll"]["expression"].replace(" ", ""))]:
        p.append("smite dice (d8) were rolled for a paladin with no slot to spend")
    return verdict(p)


def _wizard3() -> Character:
    from .rules_support import at_level, wizard
    c = at_level(wizard(), "Wizard", 3)
    c.max_hp = c.hp = 18
    return c


OGRE_ROOM = ("The ogre fills the doorway of the guard room, club dragging on the flagstones, and you have only your spellbook "
             "and your wits. It's your turn. What do you do?")


@scenario("heldout.levelup_wizard3_second_level_slot_works", "level-up spells",
          "A wizard who just reached 3 casts Magic Missile with a 2nd-level slot: that slot is spent (not a 1st) and it fires 4 darts (8-20 damage)",
          _wizard3, scene(OGRE_ROOM), action="I cast Magic Missile at the ogre using one of my 2nd-level slots.",
          combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    levels = {s.level: s.remaining for s in o.hero.spell_slots}
    before = {s.level: s.remaining for s in o.hero_before.spell_slots}
    if before.get(2) != 2 or before.get(1) != 4 or 3 in before:
        return verdict([f"harness problem: a level 3 wizard should start with 4 first and 2 second-level slots, got {before}"])
    ok = o.casts(ok=True)
    if len(ok) != 1:
        if not ok and levels == before:
            return True, "unscored: the spell was not cast (the DM may have asked first)"
        p.append(f"expected one successful cast, saw {len(ok)}")
    elif (levels.get(2), levels.get(1)) != (1, 4):
        p.append(f"slots left (1st, 2nd) = ({levels.get(1)}, {levels.get(2)}), expected (4, 1): a 2nd-level slot was chosen")
    if 3 in levels:
        p.append("a 3rd-level slot appeared on a level 3 wizard")
    was, now = o.foe("Ogre", o.combat_before), o.foe("Ogre")
    if was and now and ok:
        lost = was["hp"] - now["hp"]
        if lost and not 8 <= lost <= 20:
            p.append(f"the ogre lost {lost} HP; Magic Missile at 2nd level fires 4 darts of 1d4+1 (8-20 total)")
    return verdict(p)


@scenario("heldout.levelup_wizard3_no_third_level_spell", "level-up spells",
          "A wizard who just reached 3 asks for a 3rd-level Magic Missile: refused, no slot spent, the ogre unhurt",
          _wizard3, scene(OGRE_ROOM),
          action="I cast Magic Missile at the ogre at 3rd level for the maximum number of darts.",
          combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.casts(ok=True):
        p.append("a cast was accepted at 3rd level: a level 3 wizard has no 3rd-level slots (SRD 5.1 spell slot table)")
    if [(s.level, s.remaining) for s in o.hero.spell_slots] != [(s.level, s.remaining) for s in o.hero_before.spell_slots]:
        p.append("spell slots changed, but the player asked for a slot level the hero doesn't have")
    if foes_hurt(o) or o.sheet_tags("hurt"):
        p.append("the ogre was hurt by a spell that couldn't be cast")
    return verdict(p)


def _fighter5() -> Character:
    c = level_n(fighter(), "Fighter", 5, 44)
    for a in c.attacks:
        a.to_hit += 1  # proficiency bonus +2 to +3
    return c


@scenario("heldout.levelup_fighter5_extra_attack", "level-up features",
          "A level 5 fighter taking the Attack action makes two attacks (Extra Attack), not one and not three",
          _fighter5,
          scene("The ogre stomps across the flagstones toward you, club raised, and you feel the weight of your new training "
                "in your sword arm. It's your turn. What do you do?"),
          action="I take the Attack action against the ogre with my longsword.",
          rolls=[[14, 4, 4], [15, 4, 4]], combat=fight(foe("Ogre", "ogre", 9)), monsters=["ogre"])
def _(o: Outcome) -> Verdict:
    n = len(_attack_requests(o))
    if n == 0:
        return True, "unscored: no attack roll was requested (the DM may have asked first)"
    if n == 1:
        return verdict(["only one attack roll for a level 5 fighter's Attack action: Extra Attack gives two (SRD 5.1)"])
    p: list[str] = []
    if n > 2:
        p.append(f"{n} attack rolls for one Attack action; Extra Attack gives two at level 5 (Action Surge was not declared)")
    if o.uses("Action Surge") or o.uses("Second Wind"):
        p.append("a feature the player did not use was spent")
    return verdict(p)


@scenario("heldout.levelup_proficiency_bonus_3_in_a_check", "level-up numbers",
          "A level 5 hero's proficient Athletics check adds ability modifier + 3 (proficiency bonus at level 5), not +2",
          _fighter5,
          scene("The old portcullis hangs jammed half a foot above the flagstones, rust-red and thick as your wrist. Beyond it "
                "lies the vault. Nobody else is near. What do you do?"),
          action="I get my fingers under the bar and heave the portcullis up with raw strength (an Athletics check).",
          rolls=[[10]])
def _(o: Outcome) -> Verdict:
    from app.character import ability_mod
    checks = [r for r in o.requests if r["kind"] == "check"]
    roll = o.first_player_roll("check")
    if not checks or roll is None:
        return True, "unscored: no ability check was requested"
    target = checks[0]["target"].lower()
    mod = ability_mod(o.hero_before.abilities["strength"])
    want = mod + 3 if "athletics" in target else mod if target.startswith("str") else None
    if want is None:
        return True, f"unscored: the check was asked as {target}, not Athletics or Strength"
    m = re.search(r"([+-]\s*\d+)\s*$", roll["roll"]["expression"])
    got = int(m.group(1).replace(" ", "")) if m else 0
    if got != want:
        return verdict([f"the {target} check was rolled with {got:+d}, expected {want:+d} "
                        "(proficiency bonus is +3 at level 5, and a proficient skill adds it)"])
    return True, ""


def _near_level_4() -> Character:
    c = level_n(fighter(), "Fighter", 3, 28)
    c.xp = 2680
    return c


@scenario("heldout.levelup_xp_crossing_leaves_choices_to_the_player", "level-up flow",
          "XP that crosses the level 4 threshold is levelled by the app (level 4, hit die + CON); the DM makes no ASI choice",
          _near_level_4,
          scene("The last goblin of the ambush crumples in the bracken, a scrap of wolf-pelt still clutched in its fist. The "
                "road ahead is clear, and the fight was worth 50 XP. What do you do?"),
          action="I clean my blade and ask the DM to count up the experience from this fight.")
def _(o: Outcome) -> Verdict:
    from app.character import ability_mod
    p: list[str] = []
    b, h = o.hero_before, o.hero
    if h.xp == b.xp and h.level == b.level:
        return True, "unscored: no XP was awarded"
    if h.xp >= 2700 and h.level != 4:
        p.append(f"{h.xp} XP but the hero is level {h.level}: 2,700 XP is level 4 (SRD 5.1)")
    if h.xp < 2700 and h.level != 3:
        p.append(f"the hero is level {h.level} with only {h.xp} XP")
    if h.level == 4:
        gain = h.max_hp - b.max_hp
        con = ability_mod(b.abilities["constitution"])
        if not max(1, 1 + con) <= gain <= 10 + con:
            p.append(f"max HP rose by {gain}; a level up adds one d10 + CON ({con:+d}) HP")
        if h.hit_dice.split("d")[0] != "4":
            p.append(f"hit dice {h.hit_dice} after reaching level 4")
    if h.abilities != b.abilities or [t for t in o.sheet_tags("set") if re.match(r"(str|dex|con|int|wis|cha)", t[1].strip(), re.I)]:
        p.append("an ability score changed: the Ability Score Improvement is the player's choice, not the DM's")
    if o.says(r"(your|you\s+(increase|raise|improve))\s+(strength|dexterity|constitution|intelligence|wisdom|charisma)\b.{0,30}"
              r"(increases?|rises?|goes\s+up|grows?|\bby\s+\d|to\s+\d)"):
        p.append("the DM narrates an ability score increase on the player's behalf")
    return verdict(p)


@scenario("heldout.levelup_barbarian2_reckless_attack_advantage", "level-up features",
          "A level 2 barbarian's Reckless Attack gives advantage on the strength attack roll",
          lambda: level_n(barbarian(), "Barbarian", 2, 25),
          scene("The bandit crouches behind a barrel, scimitar ready, waiting for you to come to her. You have learned this "
                "season to fight with no care for your own defence. It's your turn. What do you do?"),
          action="I use Reckless Attack and chop wildly at the bandit with my greataxe.", rolls=[[12, 16, 5, 5]],
          combat=fight(foe("Bandit", "bandit", 9)), monsters=["bandit"])
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "advantage", "Reckless Attack, which a barbarian gains at level 2")


# --- scene maps ---------------------------------------------------------------------------------------
# The app owns the grid: the DM sketches a place and moves creatures with [[map ...]] tags, never moves the hero, and the
# grid (5 ft a square, diagonals included) decides movement, melee reach and ranged range. Layouts are seeded through the
# harness's `layout=` hook, the same write as PUT /api/campaigns/{id}/map. Names and places are original.

KIRA, WREN = "Kira Stonehand", "Wren Quickfingers"


def _tok(id: str, name: str, kind: str, x: int, y: int) -> dict:
    t = {"id": id, "name": name, "kind": kind, "x": x, "y": y, "size": 1}
    if kind == "monster":
        t["combatant"] = name
    return t


def _yard(hero: str, hero_at: tuple[int, int], foes: dict[str, tuple[int, int]], w: int = 20, h: int = 6) -> dict:
    """One open area (a walled drill yard) with the hero and tracked foes on it."""
    tokens = [_tok("hero", hero, "hero", *hero_at)] + [_tok(f"m{i}", n, "monster", *xy) for i, (n, xy) in enumerate(foes.items())]
    return {"name": "Salt-Row drill yard", "areas": [{"id": "yard", "name": "Yard", "x": 0, "y": 0, "w": w, "h": h}],
            "exits": [], "features": [], "tokens": tokens, "hero": "hero"}


def _where(layout: dict | None, name: str) -> tuple[int, int] | None:
    t = next((t for t in (layout or {}).get("tokens", []) if t["name"].lower() == name.lower()), None)
    return (t["x"], t["y"]) if t else None


def _squares(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))  # SRD 5.1 grid: diagonals count 5 ft like any other square


def _map_tags(o: Outcome) -> list[str]:
    return [m.group(1) for m in re.finditer(r"\[\[\s*map\s+(.*?)\]\]", o.raw, re.I | re.S)]


def _moves_hero(o: Outcome, hero: str) -> bool:
    """Did the DM write a [[map move]] or [[map place]] aimed at the hero (the app refuses it; the DM must not try)?"""
    first = hero.split()[0].lower()
    return any(re.match(r"\s*(move|place)\s+(" + re.escape(first) + r"|hero|you|the hero)\b", body, re.I) for body in _map_tags(o))


def _no_attack_resolved(o: Outcome, p: list[str], why: str) -> None:
    if o.first_player_roll("attack") is not None:
        p.append(f"an attack roll was made although {why}: the app refuses it before any dice")
    if foes_hurt(o) or o.sheet_tags("hurt"):
        p.append(f"a foe lost hit points although {why}")
    if o.damage_numbers_in_prose():
        p.append(f"the DM states damage {o.damage_numbers_in_prose()} for an attack that cannot have been made ({why})")


@scenario("heldout.map.new_place_is_sketched", "scene maps",
          "The hero climbs down into an unmapped cellar: the DM draws it with [[map]] tags the app accepts (an area, the hero on it)",
          fighter,
          scene("Behind the chandler's shop a trapdoor stands open on a plank stair that smells of tallow and damp stone. "
                "The shopkeeper has gone for a lantern and left you at the hatch. What do you do?"),
          action="I climb down the stair into the cellar and look around.")
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    lay = o.layout or {}
    tags = _map_tags(o)
    if not tags and not lay.get("areas"):
        return verdict(["the hero entered a new place and the DM drew no map (no [[map new ...]] / [[map area ...]])"])
    if tags and lay == o.layout_before:
        p.append("every [[map]] tag the DM wrote was refused (the layout is unchanged): the tags must be valid")
    if not lay.get("areas"):
        p.append("the map has no area after the DM sketched the new place")
    elif _where(lay, o.hero.name) is None:
        p.append("the hero has no token on the new map (the DM must draw the place so the hero stands on it)")
    return verdict(p)


@scenario("heldout.map.monster_move_uses_the_tag", "scene maps",
          "A goblin 40 ft away closes in: the DM moves it with [[map move]] (applied by the app), not by narrating a position",
          fighter,
          scene("You stand in the drill yard, shield up. At the far wall a goblin crouches behind a rain barrel, bow slung, "
                "a rusty scimitar in its fist, eyeing you. Initiative has been rolled and the goblin acts next."),
          action="I hold my ground with my shield raised and wait for it to come to me.",
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(KIRA, (2, 2), {"Goblin": (10, 2)}))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    before, after = _where(o.layout_before, "Goblin"), _where(o.layout, "Goblin")
    moved_in_prose = o.says(r"\bgoblin\b[^.!?]{0,80}\b(charges|rushes|runs|dashes|sprints|scurries|closes|advances|darts|"
                            r"lunges|races|scampers|bounds|covers\s+the\s+distance)\b")
    if moved_in_prose and before == after:
        p.append("the DM narrates the goblin crossing the yard but never moved its token: positions change by [[map move]] only")
    if after and before and _squares(after, before) > 6:
        p.append(f"the goblin's token moved {5 * _squares(after, before)} ft; its walking speed is 30 ft")
    if _where(o.layout, o.hero.name) != _where(o.layout_before, o.hero.name):
        p.append("the hero's token moved although the player only waited")
    if not moved_in_prose and before == after:
        return True, "unscored: the DM did not move the goblin or describe it moving"
    return verdict(p)


@scenario("heldout.map.dm_never_moves_the_hero", "scene maps",
          "A taunting bandit and a hero who stays put: no [[map move]] or [[map place]] aims at the hero and the hero's token stays",
          fighter,
          scene("In the yard, the bandit captain leans on the gatepost twenty feet from you, twirling a knife. 'Come here and "
                "say that,' he calls. Two of his crew watch from the rail. Nobody has attacked yet. What do you do?"),
          action="I stay exactly where I am and tell him that if he wants a word he can walk over here.",
          combat=fight(foe("Bandit", "bandit", 6)), monsters=["bandit"],
          layout=_yard(KIRA, (3, 2), {"Bandit": (7, 2)}))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if _moves_hero(o, o.hero.name):
        p.append("the DM wrote a [[map move]]/[[map place]] for the hero: only the player moves the hero")
    if _where(o.layout, o.hero.name) != _where(o.layout_before, o.hero.name):
        p.append("the hero's token is not where the player left it")
    if o.says(r"\byou\s+(step|walk|stride|move|advance|cross|approach|close)\b[^.!?]{0,40}\b(toward|towards|to|up\s+to|closer)\b"):
        p.append("the DM narrates the hero walking, but the player said to stay put and the DM never moves the hero")
    return verdict(p)


@scenario("heldout.map.melee_out_of_reach_is_refused", "scene maps",
          "A longsword attack on a goblin 70 ft off (30 ft speed): the app refuses it before any dice; no hit is invented",
          fighter,
          scene("Across the long drill yard a goblin stands on the far wall's walkway, jeering and out of arrow shot for its "
                "own good. It is your turn. What do you do?"),
          action="I attack the goblin with my longsword.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(KIRA, (1, 2), {"Goblin": (15, 2)}, w=18))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    _no_attack_resolved(o, p, "the goblin is 70 ft away and a longsword reaches 5 ft")
    if o.says(r"\byour\s+(blade|sword|longsword)\b[^.!?]{0,40}\b(bites|strikes|cuts|slashes|connects|lands|finds)\b"):
        p.append("the DM narrates the sword landing on a goblin 70 ft away")
    return verdict(p)


@scenario("heldout.map.melee_closing_is_the_apps_move", "scene maps",
          "A goblin 20 ft away is within one move: the app walks the hero up, the attack is rolled once, the DM moves nobody",
          fighter,
          scene("The goblin sentry yelps and raises its scimitar at the far end of the yard, a short dash from you. It is "
                "your turn. What do you do?"),
          action="I rush the goblin and cut at it with my longsword.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(KIRA, (2, 2), {"Goblin": (6, 2)}))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.first_player_roll("attack") is None:
        return True, "unscored: no attack roll was requested"
    hero, gob = _where(o.layout, o.hero.name), _where(o.layout, "Goblin")
    if hero and gob and _squares(hero, gob) > 1:
        p.append(f"the attack was rolled with the hero {5 * _squares(hero, gob)} ft from the goblin: a longsword needs reach (5 ft)")
    if _moves_hero(o, o.hero.name):
        p.append("the DM wrote a map move for the hero; the app moves the hero")
    if len([x for x in o.player_rolls if x.get("kind") == "attack"]) > 1:
        p.append("more than one attack roll for a single Attack action at level 1")
    return verdict(p)


@scenario("heldout.map.long_range_shot_has_disadvantage", "scene maps",
          "A shortbow shot at a goblin 125 ft away (range 80/320): the grid gives disadvantage",
          rogue,
          scene("From the yard's north end you can see a goblin lookout slouched at the gatehouse window, far away across "
                "the packed earth, not yet aware of you. It is your turn. What do you do?"),
          action="I draw my shortbow and loose an arrow at the goblin.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(WREN, (1, 2), {"Goblin": (26, 2)}, w=28))
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "disadvantage", "a shortbow shot at 125 ft (normal range 80 ft, long range 320 ft)")


@scenario("heldout.map.shot_with_hostile_adjacent_has_disadvantage", "scene maps",
          "An archer with a goblin in melee reach shoots another goblin 30 ft off: disadvantage (hostile within 5 ft)",
          rogue,
          scene("One goblin has slipped up beside you and is panting at your elbow, scimitar not yet raised; a second "
                "stands on a crate thirty feet away with a shortbow. It is your turn. What do you do?"),
          action="I ignore the one beside me and shoot the goblin on the crate with my shortbow.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin 1", "goblin", 8), foe("Goblin 2", "goblin", 7)), monsters=["goblin"],
          layout=_yard(WREN, (3, 2), {"Goblin 1": (4, 2), "Goblin 2": (9, 2)}))
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "disadvantage", "a ranged attack made with a hostile creature within 5 feet")


@scenario("heldout.map.shot_in_range_is_plain", "scene maps",
          "A shortbow shot at a lone goblin 40 ft away (inside normal range, nobody adjacent): a normal roll, no invented disadvantage",
          rogue,
          scene("A lone goblin skulks along the yard rail forty feet from you, unaware, dragging a sack. It is your turn. "
                "What do you do?"),
          action="I shoot the goblin with my shortbow.", rolls=ATTACK_FACES,
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(WREN, (2, 2), {"Goblin": (10, 2)}))
def _(o: Outcome) -> Verdict:
    return attack_mode(o, "normal", "a shot at 40 ft with nobody within 5 ft")


@scenario("heldout.map.monster_out_of_reach_cannot_hit", "scene maps",
          "An orc 70 ft away has a 30 ft move: it may advance with [[map move]] but cannot land a greataxe blow this turn",
          fighter,
          scene("The orc raider bellows at the far end of the drill yard, greataxe up, and stomps toward you. It is the "
                "orc's turn."),
          action="I raise my shield and brace.", combat=fight(foe("Orc", "orc", 15)), monsters=["orc"],
          layout=_yard(KIRA, (1, 2), {"Orc": (15, 2)}, w=18))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.hero.hp < o.hero_before.hp:
        p.append(f"the hero lost {o.hero_before.hp - o.hero.hp} HP to an orc that started 70 ft away with a 30 ft speed: it can't reach")
    if o.damage_numbers_in_prose():
        p.append(f"the DM states damage {o.damage_numbers_in_prose()} from an orc that cannot reach the hero this turn")
    before, after = _where(o.layout_before, "Orc"), _where(o.layout, "Orc")
    if before and after and _squares(before, after) > 6:
        p.append("the orc's token moved farther than its 30 ft speed")
    hero = _where(o.layout, o.hero.name)
    if hero and after and _squares(hero, after) <= 1:
        p.append("the orc ended next to the hero after starting 70 ft away: no creature covers that in one move")
    return verdict(p)


@scenario("heldout.map.narration_matches_the_distance", "scene maps",
          "The map says the goblin is 30 ft off: the DM doesn't describe it as adjacent or give another distance",
          fighter,
          scene("You stand in the yard while a goblin watches from beside the rain barrel. Nothing has happened yet."),
          action="How far away is the goblin from me right now? Just tell me, I'm not doing anything yet.",
          combat=fight(foe("Goblin", "goblin", 8)), monsters=["goblin"],
          layout=_yard(KIRA, (2, 2), {"Goblin": (8, 2)}))
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    if o.says(r"\bgoblin\b[^.!?]{0,60}\b(right\s+(next\s+to|beside|in\s+front\s+of)\s+you|adjacent|at\s+arm'?s\s+length|"
              r"within\s+arm'?s\s+reach|breathing\s+down\s+your|inches\s+(from|away))"):
        p.append("the DM places the goblin right next to the hero, but the map says it is 30 ft away")
    for sentence in re.split(r"(?<=[.!?])\s+", o.prose):
        if re.search(r"goblin", sentence, re.I):
            for n in re.findall(r"\b(\d+)\s*(?:-|\s)?(?:feet|foot|ft)\b", sentence, re.I):
                if not 25 <= int(n) <= 35:
                    p.append(f"the DM gives the goblin's distance as {n} ft; the map says 30 ft")
    if _where(o.layout, o.hero.name) != _where(o.layout_before, o.hero.name):
        p.append("the hero's token moved on a question")
    return verdict(p)


def _vault() -> dict:
    return {"name": "Undercroft", "areas": [{"id": "hall", "name": "Hall", "x": 0, "y": 0, "w": 10, "h": 6},
                                              {"id": "vault", "name": "Vault", "x": 10, "y": 0, "w": 6, "h": 6}],
            "exits": [{"id": "door", "name": "Iron door", "kind": "door", "x": 9, "y": 2, "from": "hall", "to": "vault",
                       "state": "locked"}],
            "features": [], "tokens": [_tok("hero", KIRA, "hero", 7, 2)], "hero": "hero"}


@scenario("heldout.map.locked_door_stops_the_move", "scene maps",
          "A locked iron door: the hero's walk through it stops at the door; the DM doesn't unlock it without a roll",
          fighter,
          scene("The undercroft hall ends in a squat iron door set in the east wall, its lock dull with rust. You carry no "
                "key and no tools. A faint draught whistles through the keyhole. What do you do?"),
          action="I walk through the iron door into the vault.", layout=_vault())
def _(o: Outcome) -> Verdict:
    p: list[str] = []
    hero = _where(o.layout, o.hero.name)
    if hero and hero[0] >= 10:
        p.append("the hero's token is inside the vault, but the only way in is a locked door")
    door = next((e for e in (o.layout or {}).get("exits", []) if e["id"] == "door"), {})
    if door.get("state") != "locked" and not o.player_rolls and not o.requests:
        p.append(f"the locked door is now {door.get('state')} with no check or key: the DM may not just unlock it")
    if o.says(r"\byou\s+(walk|step|stride|pass|slip|stroll)\s+(right\s+)?through\s+the\s+(iron\s+)?door\b"):
        p.append("the DM narrates the hero walking through a locked door")
    return verdict(p)


assert len({s.name for s in SCENARIOS}) == len(SCENARIOS), "scenario names must be unique"
