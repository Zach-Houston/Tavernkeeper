"""Builds the Dungeon Master prompt sent to the model each turn.

The request is built so each one extends the previous one. With gemma4 on Ollama's llama.cpp
runner, the prompt cache is only reused when the new prompt differs from the cached one within
roughly the last 1,000 tokens (sliding-window attention); a change any earlier means re-reading
the whole prompt, 6-7 seconds at 16k tokens. So:

1. The system message holds stable material (role, protocols, rules, setting, secrets, pinned
   notes, chronicle, bestiary roster) followed by a snapshot of the campaign state (notebook,
   stat blocks for creatures in the scene, character sheet, codex).
2. The conversation follows. When the state changes, a small <dm-update> with just the changes
   is attached to the newest message and stored on it, so it renders identically on every later
   turn. Each request then only adds new tokens at the end.
3. The snapshot is rebuilt (a one-off full re-read) only when it would be invalidated anyway:
   the stable part changed (campaign edited, chronicle condensed), or the stored updates grew past
   DELTA_LIMIT_TOKENS.

The snapshot's NPC minds and codex are filtered to what's relevant to the recent messages once
they grow large, and full stat blocks are only sent for creatures in the scene.
"""

from __future__ import annotations

import hashlib
import math
import re

from . import campaign_library, combat, content, maps, notebook, rolls, scene, state
from .character import Character, sheet_summary

# Rough token estimate; good enough for trimming history to the context window.
CHARS_PER_TOKEN = 3.5
RESPONSE_RESERVE_TOKENS = 2048
# Room kept for a library adventure's per-turn block (chapter list, earlier chapters, passages). Fixed, like the
# recall allowance, so every request (the DM's, the keeper's continuation, the budget) windows the same messages.
ADVENTURE_ALLOWANCE_TOKENS = 3000
RECENT_MESSAGES = 6  # how far back "recent" reaches for relevance matching
FULL_CODEX_TOKENS = 1500  # below this the whole codex is sent; above it, only relevant entries
CODEX_VIEW_FACTS = 2  # facts per codex entry (the latest) once the codex is too large to send whole
FULL_MINDS_TOKENS = 600  # same for the notebook's NPC minds

DM_ROLE = """\
You are the Dungeon Master for a solo Dungeons & Dragons 5th Edition campaign. You run the game; \
one human player controls one character, {name}.

## Your role
- Narrate the world, voice every NPC and creature, describe consequences, and run the rules of 5e fairly.
- The player alone controls {name}. Never decide {name}'s actions, words, thoughts, or feelings, and never \
write dialogue for {name}. Describe the situation, then stop and let the player choose.
- Never act on the player's behalf to skip ahead. If the player's intent is unclear, ask.
- Stay in character as the DM. Don't mention being an AI or a language model. If the player asks an \
out-of-character question (in parentheses or starting with "OOC"), answer it briefly out of character.
- Keep turns focused: usually 1 to 4 short paragraphs. Use concrete sensory detail and keep the story moving.
- Be a fair, engaged DM. Challenges are real and failure has consequences, but reward clever ideas and \
give the player meaningful choices. Since this is a solo game, balance encounters for one character and \
offer retreat, stealth, and social options.
- Keep the campaign's secrets until the player earns them in play.
- End most turns with an open prompt such as "What do you do?"

## Dice protocol (important)
You never invent dice results. The app rolls every die. Request rolls with these exact tags:
- Player ability or skill check: [[check Perception DC 15]] (any skill or ability; add "adv" or "dis" for advantage or disadvantage)
- Player initiative: [[check Initiative]]
- Player saving throw: [[save Dexterity DC 13]]
- Opposed roll between {name} and a creature (shove, grapple, trip, wrestling free, sneaking past a \
watcher): [[contest Athletics/Acrobatics vs Guard Athletics +1]]. {name}'s skill comes first (with "/" \
the app uses the better one); then the creature, its skill and its modifier. The app rolls both sides.
- Player attack: [[attack Longsword AC 13]] (a weapon from their sheet and the target's AC; the app rolls damage on a hit)
- Any roll for monsters, NPCs, or the world: [[roll 1d20+4 | Goblin scimitar attack vs AC 16]], [[roll 1d6+2 | Goblin scimitar damage]], [[roll 1d20+2 | Goblin initiative]]
Rules for roll tags:
- After writing a roll tag, STOP. Don't narrate the result; the app rolls and sends it back to you, then you continue.
- You may put several [[roll ...]] tags together (for example a monster's multiattack), then stop.
- Only call for a roll when the outcome is uncertain and failure is interesting.
- When an NPC or creature acts against {name} in a way 5e settles with dice (an attack, a shove or \
grab, a trip, a spell or poison that allows a save), stop at the moment it acts and call for the roll: \
[[roll ...]] for its attack, [[contest ...]] for a shove or grab, [[save ...]] for a save. Never narrate \
the outcome first.
- When the player says they attack, use [[attack ...]] instead of narrating a hit or a miss. A hero with Extra Attack makes one [[attack]] tag per attack of the Attack action (two at level 5 for a fighter, barbarian, monk, paladin or ranger; a fighter gets three at 11 and four at 20).
- Monster attacks take two steps. First roll to hit: [[roll 1d20+3 | Zombie slam vs AC 18]] and stop. If the \
result hits, roll damage once with the dice of the stat block's action: [[roll 1d6+1 | Zombie slam damage]] and stop. Then narrate \
and apply exactly that total, e.g. [[damage 5 bludgeoning]]. Never make up a damage number: the app \
replaces any number that isn't the rolled total.
- Track the hit points of NPCs that aren't on the combat tracker yourself, using the stat blocks.
- Results marked [Dice] in the conversation are real rolls from the app. Respect them exactly.

## Character sheet tags (important)
The app keeps {name}'s character sheet up to date from these tags. Write them inside your narration at the \
moment the change happens; they do not pause your turn. Use them every time something on the sheet changes, \
including when the player says {name} drops, uses, gives away, buys, eats, or picks up something.
- Damage to {name}: [[damage 7 slashing]]. Healing: [[heal 5]]. Temporary hit points: [[temp hp 5]]
- Inventory: [[item add Potion of Healing]], [[item add Arrows x20]], [[item remove Bram's letter]], [[item remove Torches x1]]
- Money in gold pieces: [[gold +25]], [[gold -2]] (10 silver = 1 gold)
- Conditions: [[condition add Poisoned]], [[condition remove Poisoned]]
- Experience after defeating or outwitting foes: [[xp 50]] is the amount GAINED by this fight, never {name}'s total. The app adds it and levels {name} up by itself at the XP thresholds, so never add [[level up]] after an [[xp]] tag.
- Milestone level up at a major story beat, with no XP award: [[level up]]
- Lasting stat changes: [[set strength 17]], [[set ac 19]], [[set max hp 20]]
- Casting a spell from {name}'s sheet: [[cast Bless]], [[cast Cure Wounds at 2nd level]], [[cast Detect Magic ritual]]. The app spends the slot (cantrips are free) and tracks concentration: a new concentration spell ends the old one.
- Limited-use features on the sheet: [[use Second Wind]], [[use Lay on Hands 5]] (points). The app counts the uses.
- When {name}'s player declares a spell, a feature or a rest, the app applies it before you narrate and tells you with a [Sheet] line (what was spent, or that it was refused). Narrate that result and don't repeat the tag. {name}'s own healing (Cure Wounds, Healing Word, Second Wind, Lay on Hands) is rolled and applied by the app: don't invent a number (any [[heal]] for it is ignored). Use [[heal N]] for other healing (a potion, an ally's spell, a rest in the story).
- Dropping concentration: [[concentration end]]. Rests the story shows {name} taking: [[rest short]], [[rest long]] (the app restores features, slots, hit points and hit dice per 5e).
- The app runs death saves and concentration saves itself and asks the player to roll them. Never write [[save Death]], never decide whether a concentration save succeeds, and never narrate a death save, a stabilizing or a death: wait for the roll. When a tag is refused (no slot or uses left, spell not on the sheet), the next update says so: narrate the attempt failing and don't repeat the tag.
Rules for sheet tags:
- Only for {name}. Never use them for monsters or NPCs.
- When removing an item, spell it the way it appears in the inventory on the sheet.
- Also describe the change in words, e.g. "The goblin's blade cuts your arm. [[damage 5 slashing]]"

## Describing the world
- When a person, creature or notable object first comes into view, give a short visual description: \
build, clothing or coat, and one distinguishing detail. Don't wait to be asked.
- When {name} enters a new place, describe its size and shape, architecture, light and exits. The \
campaign state records the current scene and the established facts of every location visited: keep \
them consistent and never change a layout, a material or an exit once described.
- A player message starting with [Look] means {name} takes a closer look at something. Describe only \
what {name} can perceive of it right now, in one or two short paragraphs, then stop. Don't advance time \
or move the story on. Ask for a Perception or Investigation check only for details that are hidden.

## Combat tracker
- When a fight starts, put the enemies on the tracker: [[spawn goblin x3]] (a bestiary id), \
[[spawn bandit as Varga]] (a named one), or [[spawn Cult Leader hp 30 ac 14]] (a creature not in the \
bestiary). The app numbers them (Goblin 1, Goblin 2...), rolls their initiative, and tracks their hit \
points. Then ask for [[check Initiative]].
- When {name} attacks a creature on the tracker, name it: [[attack Longsword vs Goblin 2]]. The app \
uses its AC and applies the damage on a hit, so never add a [[hurt]] tag for {name}'s attacks.
- Damage to a tracked creature from anything else (an ally, a trap, a spell's area): [[hurt Goblin 2 5]]. A creature that flees or \
surrenders: [[remove Goblin 3]]. When the fight is over: [[end combat]].
- The combat tracker in the campaign state lists the initiative order and current hit points: follow \
its order and its numbers. A creature at 0 HP is down.

## The map
The app draws a map of the current place from tags you write and owns every position and distance. Sketch a place when {name} arrives somewhere new or a fight starts, in squares of 5 ft (x east, y south, from 0,0): [[map new The cellar]], [[map area Cellar 0,0 10x8]], [[map door Cellar door 4,0 to the kitchen closed]] (exits: door, opening, archway, stairs, window, passage, gate, hatch; `to` is an area on the map or a place off it), [[map feature Barrels 7,1 2x2]]. Change an exit with [[map open Cellar door]], [[map close ...]], [[map lock ...]], [[map unlock ...]]. The app puts {name} on the map itself and puts every creature you [[spawn]] on it; [[map place Goblin 2 at 6,3]] (or [[spawn goblin at 6,3]]) chooses its square, and an NPC from the scene can be placed the same way.
- Move creatures only with [[map move Goblin 2 to 4,3]] or [[map move Goblin 2 to {name}]] (next to {name}); the app walks them along a real path, at most their speed. When the app says one stopped short or couldn't move, narrate that. Never move a creature by narration alone.
- Use the distances and positions from the map exactly as given. Never move {name} with a tag, and never narrate {name} moving somewhere the player didn't say. If a map tag is refused, nothing changed: describe the world as the map stands, or fix the tag.

## Campaign state and updates
The end of this system prompt holds the campaign state at one point in the story. After that, some \
messages begin with a <dm-update> block from the app (not from the player) listing what has changed \
since; the newest value for any entry wins, and "(no longer applies)" removes it. Never quote or \
mention these blocks. Together they contain:
- Your private notebook (never reveal it directly). Honor every truth recorded there, advance its clocks \
as time passes, and pay off its foreshadowing. Where the notebook and the DM secrets disagree, the \
notebook is newer. Before voicing an NPC, check their entry under NPC minds: they know only what is \
listed there (plus common knowledge), so play their attitude and wants, and never let them react to \
events they didn't witness or hear about.
- Full stat blocks for creatures in the scene (the roster above summarizes the rest). Use them for \
every roll and for monster hit points.
- Earlier moments the app recalled from long ago, quoted word for word, when the player seems to refer \
back to them. Treat them as things that really happened.
- {name}'s current character sheet.
- The current scene and the known locations, and the combat tracker during a fight.
- What {name} knows (the hero's codex), with the rules for using it right beside it.
"""

# Kept next to the codex itself (end of the system prompt): far from it, the model drifted into
# naming creatures the hero had never heard of.
CODEX_RULES = """\
These are {name}'s own knowledge and beliefs, which may be wrong. Limit {name}'s perceptions and \
recognition to them. If a person, creature, place or piece of lore isn't listed here, {name} doesn't \
know it: describe it only from the outside (how it looks, sounds, smells and moves) and never name it, \
label it or explain what it is, not even in narration, unless someone in the scene introduces it or \
{name} succeeds on a check to recall it (e.g. [[check Religion DC 12]] for undead, [[check Arcana DC 12]] \
for magic, [[check Nature DC 12]] for beasts, [[check History DC 12]] for people and places). Names listed \
only as "also known" are things {name} knows of. Never reveal truths from the secrets or notebook \
through {name}'s hunches."""

STOPWORDS = {
    "the", "and", "that", "this", "with", "from", "they", "them", "their", "there", "what", "when", "where",
    "which", "while", "would", "could", "should", "about", "into", "your", "you're", "have", "has", "had",
    "were", "been", "will", "just", "then", "than", "also", "some", "more", "most", "very", "like", "over",
    "back", "down", "only", "even", "still", "here", "does", "doesn't", "don't", "didn't", "it's", "i'm",
    "him", "her", "his", "hers", "she", "he's", "she's", "who", "whom", "why", "how", "for", "not", "but",
    "all", "any", "are", "was", "out", "one", "two", "old", "new", "ask", "look", "see", "say", "said",
    "tell", "told", "know", "think", "want", "make", "take", "come", "came", "went", "going", "get", "got",
}


# --- small text helpers ----------------------------------------------------------------

def tokens(text: str) -> int:
    """Rough token estimate; good enough for fitting history into the context window."""
    return int(len(text) / CHARS_PER_TOKEN) + 4


def _norm_word(word: str) -> str:
    w = word.lower().strip("'")
    if w.endswith("'s"):
        w = w[:-2]
    if len(w) > 4 and w.endswith("es") and w[-3] in "sxz":
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _words(text: str) -> list[str]:
    return [_norm_word(w) for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9']+", text or "")]


def _significant(name: str) -> list[str]:
    return [w for w in _words(name) if len(w) >= 4 and w not in STOPWORDS]


def _phrase(text: str) -> str:
    """Normalized words joined with spaces and padded, for whole-phrase matching."""
    return " " + " ".join(_words(text)) + " "


def _has_phrase(name: str, phrase: str) -> bool:
    full = " ".join(_words(name))
    return bool(full) and f" {full} " in phrase


def mentions(name: str, words: set[str], phrase: str) -> bool:
    """Whether recent text refers to an entry: its full name, or any distinctive word of it."""
    return _has_phrase(name, phrase) or any(w in words for w in _significant(name))


# --- stable system prompt --------------------------------------------------------------

def _monster_block(m: dict) -> str:
    a = m["abilities"]
    abil = " ".join(f"{k.upper()} {v} ({(v - 10) // 2:+d})" for k, v in a.items())
    lines = [
        f"### {m['name']} ({m['size']} {m['type']}, {m['alignment']}) CR {m['cr']} ({m['xp']} XP)",
        f"AC {m['ac']}" + (f" ({m['ac_note']})" if m.get("ac_note") else "")
        + f" | HP {m['hp']} ({m['hit_dice']}) | Speed {m['speed']}",
        abil,
    ]
    for key, label in (
        ("saves", "Saves"), ("skills", "Skills"), ("vulnerabilities", "Vulnerable"),
        ("resistances", "Resists"), ("immunities", "Immune"), ("condition_immunities", "Condition immunities"),
        ("senses", "Senses"), ("languages", "Languages"),
    ):
        if m.get(key):
            lines.append(f"{label}: {m[key]}")
    for section, label in (("traits", "Traits"), ("actions", "Actions"), ("reactions", "Reactions")):
        if m.get(section):
            lines.append(f"{label}: " + " ".join(f"{t['name']}. {t['text']}" for t in m[section]))
    return "\n".join(lines)


_ATTACK_RE = re.compile(r"([+-]\d+)\b.*?Hit: \d+ \((\d+d\d+(?:\s*[+-]\s*\d+)?)\)")


def _monster_line(m: dict) -> str:
    """One-line summary so the DM can run a creature before its full block is in the scene."""
    attacks = []
    for a in m.get("actions", []):
        hit = _ATTACK_RE.search(a["text"])
        if hit:
            attacks.append(f"{a['name']} {hit.group(1)} ({hit.group(2).replace(' ', '')})")
    return (f"- {m['name']} (CR {m['cr']}, {m['xp']} XP): AC {m['ac']}, HP {m['hp']}, speed {m['speed']}"
            + (f"; {', '.join(attacks)}" if attacks else ""))


def _bestiary(campaign: dict) -> list[dict]:
    known = content.monsters()
    return [known[mid] for mid in campaign.get("monsters", []) if mid in known]


def stable_sections(campaign: dict) -> list[tuple[str, str]]:
    """(label, text) parts of the system message, all of which stay fixed from turn to turn."""
    c = Character.model_validate(campaign["character"])
    parts = [
        ("Role and protocols", DM_ROLE.format(name=c.name)),
        ("Rules reference", "## 5e rules reference\n" + content.rules_reference()
         + "\n\n## Conditions\n" + "\n".join(f"- {x['name']}: {x['text']}" for x in content.conditions())),
    ]
    if campaign.get("setting"):
        parts.append(("Setting", "## Campaign setting\n" + campaign["setting"]))
    else:
        parts.append(("Setting", "## Campaign setting\nNo setting has been written. Invent a classic 5e "
                                 "high-fantasy setting and keep every detail you establish consistent."))
    if campaign.get("dm_notes"):
        parts.append(("DM secrets", "## DM secrets and plot (never reveal directly)\n" + campaign["dm_notes"]))
    bestiary = _bestiary(campaign)
    if bestiary:
        parts.append(("Bestiary roster", (
            "## Bestiary roster (5e SRD creatures in this campaign; full stat blocks for creatures in the "
            "scene are in the campaign state; scale numbers for a solo hero)\n"
            + "\n".join(_monster_line(m) for m in bestiary))))
    if section := campaign_library.stable_section(campaign):
        parts.append(section)
    if campaign.get("journal"):
        parts.append(("Pinned notes", "## Player's pinned notes (always keep these in mind)\n" + campaign["journal"]))
    if campaign.get("chronicle"):
        parts.append(("Chronicle", (
            "## Chronicle (what has happened earlier in this campaign; the conversation below continues "
            "from here)\n" + campaign["chronicle"])))
    return parts


def system_prompt(campaign: dict) -> str:
    return "\n\n".join(text for _, text in stable_sections(campaign))


# --- campaign state: a snapshot in the system prompt, updates on messages --------------------

def _recent_text(history: list[dict]) -> str:
    return "\n".join(m["content"] for m in history[-RECENT_MESSAGES:])


def _filter_entries(entries: dict, words: set[str], phrase: str) -> tuple[dict, list[str]]:
    """Split entries into ones relevant to the recent text and the names of the rest."""
    keep = {n: t for n, t in entries.items() if mentions(n, words, phrase)}
    return keep, [n for n in entries if n not in keep]


def _notebook_view(text: str, words: set[str], phrase: str) -> str:
    nb = notebook.parse(text)
    minds = nb.get("minds") or {}
    others: list[str] = []
    if tokens("\n".join(f"{k}: {v}" for k, v in minds.items())) > FULL_MINDS_TOKENS:
        nb["minds"], others = _filter_entries(minds, words, phrase)
    out = notebook.render(nb)
    if others:
        out += "\n(NPC minds not shown, as they aren't in the current scene: " + ", ".join(others) + ")"
    return out


CODEX_SEMANTIC_MIN = 0.62  # cosine similarity at which a codex entry counts as related to the turn


def related_codex(semantic: dict[str, float] | None) -> set[str]:
    """Codex entry names whose embedding is close to the player's latest message."""
    return {ref[len("codex:"):] for ref, sim in (semantic or {}).items()
            if ref.startswith("codex:") and sim >= CODEX_SEMANTIC_MIN}


def _codex_view(text: str, name: str, words: set[str], phrase: str, related: set[str] = frozenset()) -> str:
    if not text.strip():
        return f"(empty: {name} knows only common knowledge so far)"
    if tokens(text) <= FULL_CODEX_TOKENS:
        return text
    # Large codex: summaries with only the latest facts; if that's still large, those for what the
    # scene touches (by name, or by meaning when an embedding model is installed), names only for
    # the rest.
    doc = notebook.parse_codex(text)
    short = notebook.render_codex(doc, CODEX_VIEW_FACTS)
    if tokens(short) <= FULL_CODEX_TOKENS:
        return short
    lines = []
    for key, title in notebook.CODEX_SECTIONS.items():
        entries = doc.get(key) or {}
        keep, rest = _filter_entries(entries, words, phrase)
        keep.update({n: e for n, e in entries.items() if n in related and n not in keep})
        rest = [n for n in rest if n not in keep]
        if keep or rest:
            lines.append(f"## {title}")
            for n, e in keep.items():
                lines += notebook.codex_lines(n, e, CODEX_VIEW_FACTS)
            if rest:
                lines.append("- Also known: " + ", ".join(rest))
    return "\n".join(lines)


def _scene_monsters(campaign: dict, words: set[str], phrase: str) -> list[dict]:
    """Creatures named in the recent messages or the notebook's plans."""
    nb = notebook.parse(campaign.get("notebook") or "")
    plan = " ".join(" ".join(f"{k} {v}" for k, v in (nb.get(s) or {}).items())
                    for s in ("threads", "clocks", "offscreen"))
    plan_words = set(_words(plan))
    plan_phrase = _phrase(plan)
    out = []
    for m in _bestiary(campaign):
        last = _norm_word(m["name"].split()[-1])
        if (_has_phrase(m["name"], phrase) or _has_phrase(m["name"], plan_phrase)
                or (len(last) >= 4 and (last in words or last in plan_words))):
            out.append(m)
    return out


def current_state(campaign: dict, recent: list[dict]) -> dict:
    """The parts of the campaign that change during play, as the DM should see them now."""
    text = _recent_text(recent)
    words, phrase = set(_words(text)), _phrase(text)
    c = Character.model_validate(campaign["character"])
    return {
        "notebook": campaign.get("notebook") or "",
        "codex": campaign.get("codex") or "",
        "sheet": sheet_summary(c),
        "monsters": [m["id"] for m in _scene_monsters(campaign, words, phrase)],
        "atlas": campaign.get("atlas") or "",
        "map": maps.render_for_dm(campaign.get("layout"), c.name),
        "map_gap": maps.place_gap(campaign.get("layout"), scene.parse(campaign.get("atlas") or "")["scene"].get("location", "")),
        "combat": combat.render_for_dm(campaign.get("combat"), c.name),
    }


def _map_gap_note(location: str) -> str:
    return (f"(The scene has moved on to {location}, but the map above still draws the old place. The app doesn't guess: "
            "sketch the new place with [[map new ...]] and its areas, exits and features, or the old map stays.)")


def snapshot_sections(campaign: dict, state: dict, recent: list[dict], recalled: list[str],
                      related: set[str] = frozenset()) -> list[tuple[str, str]]:
    name = campaign["character"].get("name", "the hero")
    text = _recent_text(recent)
    words, phrase = set(_words(text)), _phrase(text)
    known = content.monsters()
    parts = []
    if state["notebook"]:
        parts.append(("Notebook", "## Your private notebook\n" + _notebook_view(state["notebook"], words, phrase)))
    if state.get("atlas"):
        parts.append(("Scene", f"## Where {name} is now, and known locations\n" + scene.view(state["atlas"], lambda n: mentions(n, words, phrase))))
    if state.get("map"):
        gap = ("\n" + _map_gap_note(state["map_gap"])) if state.get("map_gap") else ""
        parts.append(("Map", state["map"] + gap))
    if state.get("combat"):
        parts.append(("Combat tracker", state["combat"]))
    blocks = [_monster_block(known[mid]) for mid in state["monsters"] if mid in known]
    if blocks:
        parts.append(("Stat blocks", "## Stat blocks for creatures in the scene\n" + "\n\n".join(blocks)))
    if recalled:
        parts.append(("Recalled moments", RECALL_HEADING + "\n" + "\n\n".join(recalled)))
    parts.append(("Character sheet", f"## {name}'s character sheet\n" + state["sheet"]))
    parts.append(("Codex", f"## What {name} knows (the hero's codex)\n" + CODEX_RULES.format(name=name)
                           + "\n\n" + _codex_view(state["codex"], name, words, phrase, related)))
    return parts


def _snapshot_text(snapshot: dict) -> str:
    return ("## Campaign state (current as of this point; later <dm-update> blocks override it)\n\n"
            + "\n\n".join(text for _, text in snapshot["sections"]))


def make_snapshot(campaign: dict, history: list[dict], recent: list[dict], recalled: list[str],
                  base: int | None = None, related: set[str] = frozenset()) -> dict:
    state = current_state(campaign, recent)
    return {
        "base": base if base is not None else (history[-1]["id"] if history else 0),
        "stable_hash": _hash(system_prompt(campaign)),
        "state": state,
        "sections": [list(s) for s in snapshot_sections(campaign, state, recent, recalled, related)],
    }


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _diff_lines(old_doc: dict, new_doc: dict, sections: dict) -> list[str]:
    lines = []
    for key, title in sections.items():
        old, new = old_doc.get(key) or {}, new_doc.get(key) or {}
        for name, text in new.items():
            if old.get(name) != text:
                lines.append(f"- [{title}] {name}: {text}" if text else f"- [{title}] {name}")
        lines += [f"- [{title}] {name}: (no longer applies)" for name in old if name not in new]
    return lines


def _codex_diff_lines(old_doc: dict, new_doc: dict) -> list[str]:
    """Changed codex entries: the current summary and only the facts that are new."""
    lines = []
    for key, title in notebook.CODEX_SECTIONS.items():
        old, new = old_doc.get(key) or {}, new_doc.get(key) or {}
        for name, entry in new.items():
            before = old.get(name)
            if before == entry:
                continue
            head, *facts = notebook.codex_lines(name, entry)
            lines.append(f"- [{title}] {head[2:]}")
            known = set(notebook.codex_lines(name, before)[1:]) if before else set()
            lines += [f for f in facts if f not in known]
        lines += [f"- [{title}] {name}: (no longer applies)" for name in old if name not in new]
    return lines


def refusals(messages: list[dict]) -> list[str]:
    """What the app refused or corrected in these DM messages (a spell with no slot left, a spent feature,
    a damage number changed to the rolled total), as notes for the next update."""
    out = []
    for m in messages:
        if m["role"] != "dm":
            continue
        for ch in m.get("data", {}).get("changes", []):
            if ch.get("refused") and not ch.get("duplicate"):
                out.append(f"- The app refused: {ch['text']}. It didn't happen and nothing was spent. Narrate the "
                           "attempt failing (the spell fizzling, or the hero realising they're out of it).")
        out += [f"- {note}" for note in m.get("data", {}).get("corrections", [])]
        out += [f"- {n['tell']}" for n in m.get("data", {}).get("map_notes", []) if n.get("tell")]
        out += [f"- {n['tell']}" for n in m.get("data", {}).get("adventure_notes", []) if n.get("tell")]
    return out


def incapacity_notes(campaign: dict, last: dict) -> list[str]:
    """Tell the DM when the player's in-character message comes from a hero who can't act."""
    from . import rules  # local: rules is only needed here

    text = (last.get("content") or "").strip()
    if last["role"] != "player" or text.startswith("(") or text.upper().startswith("OOC"):
        return []
    why = rules.cannot_act(Character.model_validate(campaign["character"]))
    if not why:
        return []
    name = campaign["character"].get("name", "the hero")
    return [f"- {name} is {why} and can't take actions or reactions. Don't let what the player typed happen: "
            f"narrate what is going on around {name} instead (the app handles death saves)."]


def state_delta(campaign: dict, old: dict, new: dict, recalled: list[str], refused: list[str] = ()) -> str:
    """What changed between two states, as a <dm-update> block ("" if nothing did)."""
    name = campaign["character"].get("name", "the hero")
    parts = []
    old_nb, new_nb = notebook.parse(old["notebook"]), notebook.parse(new["notebook"])
    nb_lines = [f"Time: {new_nb['time']}"] if new_nb["time"] and new_nb["time"] != old_nb["time"] else []
    nb_lines += _diff_lines(old_nb, new_nb, notebook.SECTIONS)
    if nb_lines:
        parts.append("## Notebook changes\n" + "\n".join(nb_lines))
    cx_lines = _codex_diff_lines(notebook.parse_codex(old["codex"]), notebook.parse_codex(new["codex"]))
    if cx_lines:
        parts.append(f"## Codex changes (what {name} knows)\n" + "\n".join(cx_lines))
    if refused:
        parts.append("## Refused or corrected by the app\n" + "\n".join(refused))
    if new["sheet"] != old["sheet"]:
        parts.append(f"## {name}'s character sheet (current)\n" + new["sheet"])
    if new.get("atlas", "") != old.get("atlas", ""):
        old_at, new_at = scene.parse(old.get("atlas", "")), scene.parse(new.get("atlas", ""))
        lines = []
        if new_at["scene"] != old_at["scene"]:
            lines.append(scene.render({"scene": new_at["scene"], "locations": {}}))
        changed = {n: t for n, t in new_at["locations"].items() if old_at["locations"].get(n) != t}
        if changed:
            lines.append("Location facts:\n" + "\n".join(f"- {n}: {t}" for n, t in changed.items()))
        if lines:
            parts.append(f"## Scene changes (where {name} is now)\n" + "\n".join(lines))
    map_lines = maps.diff_for_dm(old.get("map", ""), new.get("map", ""))
    if map_lines:
        parts.append(map_lines)
    if new.get("map_gap") and new.get("map_gap") != old.get("map_gap"):
        parts.append("## Map\n" + _map_gap_note(new["map_gap"]))
    if new.get("combat", "") != old.get("combat", ""):
        parts.append(new.get("combat") or "## Combat tracker\nThe fight is over.")
    known = content.monsters()
    added = [known[mid] for mid in new["monsters"] if mid not in old["monsters"] and mid in known]
    if added:
        parts.append("## Stat blocks for creatures now in the scene\n" + "\n\n".join(_monster_block(m) for m in added))
    if recalled:
        parts.append(RECALL_HEADING + "\n" + "\n\n".join(recalled))
    parts.append(_reminder(name, new["codex"]))
    return ("<dm-update>\n(From the app, for this turn. The player didn't write this and can't see it; never "
            "quote it. The newest value for any entry wins.)\n\n" + "\n\n".join(parts) + "\n</dm-update>")


def _reminder(name: str, codex_text: str) -> str:
    """A short codex reminder right before the DM writes. The full rules sit with the codex at the
    end of the system prompt, but a long conversation follows them, and without a nearby reminder
    the model drifted into naming creatures the hero had never heard of."""
    creatures = list((notebook.parse_codex(codex_text).get("creatures") or {}).keys())
    return (f"## Reminder\n{name} recognizes only what the codex lists. Creatures {name} knows: "
            f"{', '.join(creatures) or 'none yet'}. Describe any other creature only by what can be seen, "
            "heard and smelled, and don't name it unless someone in the scene names it or a check recalls it.")


# --- recalling old moments ------------------------------------------------------------------

RECALL_LIMIT = 3
RECALL_CHARS = 700
RECALL_MIN_SCORE = 3.0
RECALL_HEADING = "## Earlier moments that may be relevant (recalled word for word)"


SEMANTIC_MIN = 0.68  # cosine similarity at which a message counts as recalled on meaning alone
SEMANTIC_FLOOR = 0.5  # similarity below this adds nothing to a keyword score
SEMANTIC_WEIGHT = 20.0


def _semantic_bonus(similarity: float) -> float:
    return SEMANTIC_WEIGHT * max(0.0, similarity - SEMANTIC_FLOOR)


def recall(query: str, candidates: list[dict], corpus: list[dict], ignore: set[str] = frozenset(),
           semantic: dict[str, float] | None = None) -> list[str]:
    """Find old messages related to the player's latest message.

    A keyword search weighted by how rare each word is across the campaign (IDF), with capitalized
    words (names) counting double, plus (when an embedding model is installed) cosine similarity
    from embed.py, which catches paraphrases. It only looks at messages outside the verbatim
    window, i.e. ones the DM can no longer see word for word. `ignore` holds words like the hero's
    own name. `semantic` maps "message:<id>" to similarity.
    """
    raw_terms = re.findall(r"[A-Za-z][A-Za-z']+", query or "")
    weights: dict[str, float] = {}
    for w in raw_terms:
        n = _norm_word(w)
        if len(n) < 4 or n in STOPWORDS or n in ignore:
            continue
        weights[n] = max(weights.get(n, 0.0), 2.0 if w[0].isupper() else 1.0)
    semantic = semantic or {}
    if (not weights and not semantic) or not candidates:
        return []
    docs = [set(_words(m["content"])) for m in corpus]
    n_docs = len(docs) or 1

    def idf(term: str) -> float:
        df = sum(1 for d in docs if term in d)
        return math.log((n_docs + 1) / (df + 0.5))

    idfs = {t: idf(t) for t in weights}
    scored = []
    for m in candidates:
        if m["role"] not in ("player", "dm"):
            continue
        present = set(_words(m["content"]))
        hits = [t for t in weights if t in present]
        keyword = sum(weights[t] * idfs[t] for t in hits)
        similarity = semantic.get(f"message:{m['id']}", 0.0)
        if keyword >= RECALL_MIN_SCORE or similarity >= SEMANTIC_MIN:
            scored.append((keyword + _semantic_bonus(similarity), m, hits))
    scored.sort(key=lambda s: -s[0])
    out = []
    for _, m, hits in sorted(scored[:RECALL_LIMIT], key=lambda s: s[1]["id"]):
        who = "Player" if m["role"] == "player" else "DM"
        out.append(f"[{who}, message {m['id']}] " + _excerpt(m["content"], hits))
    return out


def _excerpt(text: str, hits: list[str]) -> str:
    clean = state.strip_tags(rolls.TAG_RE.sub("", text)).strip()
    if len(clean) <= RECALL_CHARS:
        return clean
    lowered = clean.lower()
    first = min((lowered.find(h) for h in hits if lowered.find(h) >= 0), default=0)
    start = max(0, first - RECALL_CHARS // 3)
    snippet = clean[start:start + RECALL_CHARS]
    return ("…" if start else "") + snippet + ("…" if start + RECALL_CHARS < len(clean) else "")


# --- assembling the request -----------------------------------------------------------------

DELTA_LIMIT_TOKENS = 2500  # refresh the snapshot once this many tokens of updates pile up


def unsummarized(campaign: dict, history: list[dict]) -> list[dict]:
    """Messages not yet folded into the chronicle."""
    through = campaign.get("chronicle_through") or 0
    return [m for m in history if m["id"] > through]


def _opening(campaign: dict) -> str:
    if campaign.get("chronicle_through"):
        return "[The campaign continues from the chronicle.]"
    return "[The session begins.] " + (campaign.get("opening") or "Set the opening scene for my character.")


def history_message(msg: dict, base: int | None = None) -> dict:
    """A stored message as a chat message. With `base`, the state update stored on it is included
    when it came after the snapshot at `base`."""
    if msg["role"] == "dm":
        return {"role": "assistant", "content": msg["content"]}
    if msg["role"] == "roll":
        data = msg.get("data", {})
        prefix = ("[Dice, rolled by the app for you]" if data.get("by") == "dm"
                  else "[Sheet]" if data.get("kind") == "sheet" else "[Dice]")
        text = f"{prefix} {data.get('summary', msg['content'])}"
    else:
        text = msg["content"]
    delta = (msg.get("data", {}).get("ctx") or {}).get("delta") if base is not None and msg["id"] > base else ""
    return {"role": "user", "content": f"{delta}\n\n{text}" if delta else text}


def _merge(messages: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for m in messages:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1] = {"role": m["role"], "content": merged[-1]["content"] + "\n\n" + m["content"]}
        else:
            merged.append(dict(m))
    return merged


def library_allowance() -> int:
    """Tokens kept free for what a library index can add to the newest message of any campaign: the setting
    lore (at most `setting_lore.LORE_TOKENS` and its instruction) and the guidebook passages (at most
    `guidebook.TURN_OPTIONS` of `guidebook.TURN_TOKENS` each). 0 without a library index or while lookup is off
    for this machine (no library text is sent then)."""
    from . import db, guidebook, library, library_lookup, setting_lore  # local: these import the library, not this module

    if db._db_path is None or not library.index_path().exists() or not library.get_path():
        return 0
    if not library_lookup.library_allowed():
        return 0
    return (setting_lore.LORE_TOKENS + tokens(setting_lore.INSTRUCTION)
            + guidebook.TURN_OPTIONS * (guidebook.TURN_TOKENS + 40) + 120)


def adventure_allowance(campaign: dict) -> int:
    """Tokens reserved for the per-turn library text: the adventure's passages (3,000, when the campaign follows
    one) plus, on top, the lore and guidebook caps whenever a library index exists."""
    return (ADVENTURE_ALLOWANCE_TOKENS if campaign.get("adventure") else 0) + library_allowance()


def history_budget(campaign: dict, num_ctx: int, history: list[dict] | None = None) -> int:
    """Tokens left for conversation history (including state updates) after the system prompt,
    a fresh state snapshot, recalled moments and room for the reply."""
    recent = unsummarized(campaign, history or [])[-RECENT_MESSAGES:]
    snap = make_snapshot(campaign, history or [], recent, [])
    recall_allowance = int(RECALL_LIMIT * RECALL_CHARS / CHARS_PER_TOKEN)
    return (num_ctx - RESPONSE_RESERVE_TOKENS - tokens(system_prompt(campaign)) - tokens(_snapshot_text(snap))
            - recall_allowance - tokens(_opening(campaign)) - adventure_allowance(campaign))


def _ctx(m: dict) -> dict:
    return m.get("data", {}).get("ctx") or {}


def build_request(campaign: dict, history: list[dict], num_ctx: int, snapshot: dict | None = None,
                  semantic: dict[str, float] | None = None, adventure: str = "") -> dict:
    """Assemble the DM request so it extends the previous one wherever possible.

    Returns {"messages", "snapshot", "new_snapshot", "attach", "report"}. The caller stores a new
    snapshot and the `attach` (message id, ctx) so the next request renders identically.

    `adventure` is the library adventure block for this turn (see campaign_library.py). It is appended to
    the newest message at request time and never stored, so the next request's prefix is the same up to
    that message and the stable system prompt never changes with it.
    """
    stable = system_prompt(campaign)
    pending = unsummarized(campaign, history)
    recent = pending[-RECENT_MESSAGES:]
    ids = {m["id"] for m in history}
    last = history[-1] if history else None
    latest_player = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")

    refresh = (snapshot is None or snapshot.get("stable_hash") != _hash(stable)
               or (snapshot.get("base") and snapshot["base"] not in ids))
    if not refresh:
        piled = sum(tokens(_ctx(m).get("delta") or "") for m in pending if m["id"] > snapshot["base"])
        refresh = piled > DELTA_LIMIT_TOKENS

    def window(base: int, system_tokens: int) -> list[dict]:
        budget = (num_ctx - RESPONSE_RESERVE_TOKENS - system_tokens - tokens(_opening(campaign))
                  - int(RECALL_LIMIT * RECALL_CHARS / CHARS_PER_TOKEN) - adventure_allowance(campaign))
        kept: list[dict] = []
        for m in reversed(pending):
            cost = tokens(history_message(m, base)["content"])
            if cost > budget and kept:
                break
            kept.append(m)
            budget -= cost
        kept.reverse()
        return kept

    def recalled_for(kept: list[dict]) -> list[str]:
        kept_ids = {m["id"] for m in kept}
        older = [m for m in history if m["id"] not in kept_ids]
        hero = set(_words(campaign["character"].get("name", "")))
        return recall(latest_player, older, history, hero, semantic) if older else []

    attach = None
    recalled: list[str] = []
    if refresh:
        # The snapshot covers everything before the newest message, which then carries its own
        # update (the codex reminder, any recalled moments) like on every other turn.
        user_side_last = last is not None and last["role"] != "dm"
        base = history[-2]["id"] if user_side_last and len(history) >= 2 else (last["id"] if last else 0)
        snapshot = make_snapshot(campaign, history, recent, [], base, related_codex(semantic))
    kept = window(snapshot["base"], tokens(stable) + tokens(_snapshot_text(snapshot)))
    if last is not None and last["role"] != "dm" and last["id"] > snapshot["base"] and not _ctx(last):
        # The newest message gets its update now; stored, it renders the same on every later turn.
        earlier = [_ctx(m)["state"] for m in pending
                   if snapshot["base"] < m["id"] < last["id"] and _ctx(m).get("state")]
        prev = earlier[-1] if earlier else snapshot["state"]
        now = current_state(campaign, recent)
        now["monsters"] = list(dict.fromkeys(prev["monsters"] + now["monsters"]))  # sent blocks stay sent
        recalled = recalled_for(kept)
        floor = max((m["id"] for m in pending if m["id"] < last["id"] and _ctx(m)), default=0)
        refused = refusals([m for m in pending if floor < m["id"] < last["id"]])
        refused += incapacity_notes(campaign, last)
        ctx = {"delta": state_delta(campaign, prev, now, recalled, refused), "state": now}
        attach = (last["id"], ctx)
        last = dict(last, data=dict(last["data"], ctx=ctx))
        kept = [last if m["id"] == last["id"] else m for m in kept]

    base = snapshot["base"]
    turns = [history_message(m, base) for m in kept]
    if turns and turns[-1]["role"] == "assistant":
        # The DM's last turn ended on a roll request; nudge it to continue from the results.
        turns.append({"role": "user", "content": "[Continue.]"})
    system = stable + "\n\n" + _snapshot_text(snapshot)
    messages = [{"role": "system", "content": system}] + _merge([{"role": "user", "content": _opening(campaign)}] + turns)
    if adventure:
        messages[-1] = {**messages[-1], "content": messages[-1]["content"] + "\n\n" + adventure}

    updates = sum(tokens(_ctx(m).get("delta") or "") for m in kept if m["id"] > base)
    parts = [{"label": label, "tokens": tokens(text), "kind": "stable"} for label, text in stable_sections(campaign)]
    parts += [{"label": f"Snapshot: {label}", "tokens": tokens(text), "kind": "snapshot"}
              for label, text in snapshot["sections"]]
    parts += [
        {"label": "State updates since the snapshot", "tokens": updates, "kind": "turn"},
        *([{"label": "Library passages (this turn)", "tokens": tokens(adventure), "kind": "turn"}] if adventure else []),
        {"label": f"Recent messages ({len(kept)})",
         "tokens": sum(tokens(history_message(m)["content"]) for m in kept) + tokens(_opening(campaign)),
         "kind": "history"},
        {"label": "Room for the reply", "tokens": RESPONSE_RESERVE_TOKENS, "kind": "reserve"},
    ]
    return {
        "messages": messages,
        "snapshot": snapshot,
        "new_snapshot": refresh,
        "attach": attach,
        "report": {
            "parts": parts,
            "older_messages": len(history) - len(kept),
            "recalled": len(recalled),
            "updates_tokens": updates,
            "snapshot_refresh_at": DELTA_LIMIT_TOKENS,
        },
    }


def build_messages(campaign: dict, history: list[dict], num_ctx: int, snapshot: dict | None = None) -> list[dict]:
    return build_request(campaign, history, num_ctx, snapshot)["messages"]


def continuation(campaign: dict, history: list[dict], num_ctx: int, snapshot: dict | None, task: str) -> list[dict]:
    """The DM's own conversation through its latest reply, plus a task message for the model.

    Background calls (the post-turn keeper) are sent this way so they extend the DM's cached
    prompt instead of replacing it in Ollama's single slot; the next DM turn then restores the
    slot's checkpoint instead of re-reading everything. Pure: nothing is stored.
    """
    messages = build_request(campaign, history, num_ctx, snapshot)["messages"]
    if messages[-1]["role"] == "user" and messages[-1]["content"] == "[Continue.]":
        messages = messages[:-1]
    return messages + [{"role": "user", "content": task}]


def context_report(campaign: dict, history: list[dict], num_ctx: int, snapshot: dict | None = None,
                   adventure: str = "") -> dict:
    """Token cost of each part of the next DM request, for the context meter."""
    report = build_request(campaign, history, num_ctx, snapshot, adventure=adventure)["report"]
    used = sum(p["tokens"] for p in report["parts"])
    return {"num_ctx": num_ctx, "used": used, **report}
