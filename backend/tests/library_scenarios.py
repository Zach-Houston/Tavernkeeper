"""Model-in-the-loop scenarios for the library features, made at run time from the user's own index.

Nothing from any book is written here: the committed code holds generic templates, the word lists that tell a
proper noun from an ordinary word, and checkers. A scenario's names, chapters and passages are read from the index
while the eval runs (`generate`), used only to build the prompts and the expected-name sets, and never reach a
report, the console or a log: results carry scenario ids (`adv-07.opening`), template names, counts, booleans and
failure categories from the fixed lists below. Checkers judge outcomes (what the DM was given, which tags the app
applied, which rolls were asked for, whether the reply names something from the passages), never exact wording.

The runner is library_eval.py; the offline tests are test_library_eval.py.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from app import campaign_library, content, guidebook, library_lookup as lk, rules, setting_lore

Verdict = tuple[bool, str]

TEMPLATES = ("opening", "follow", "chapter-move", "whats-next", "lore", "guidebook")
# How many scenarios of each template to draw from the index (spread evenly over the books that qualify).
# Per half (see SETS): the tuning half and the held-out half are each sampled this many times.
SAMPLE = {"opening": 6, "follow": 6, "chapter-move": 6, "whats-next": 5, "lore": 5, "guidebook": 3}
SETS = ("tune", "heldout", "all")
LORE_PER_BOOK = 4           # setting chapters used as places, per setting book
LORE_FORMS = ("asks", "in")   # how the party brings up a setting place: asks about it, or stands in it
CHAPTER_PAGES = 30          # pages of a chapter read to find its names
MIN_NAMES = 3               # a chapter with fewer proper nouns than this can't be name-checked
SLACK = 12                  # tokens/words a cap may be exceeded by (the "..." marks an excerpt adds)

# The fixed failure vocabulary: a report never carries anything else.
CATEGORIES = (
    "no library context", "no passage in context", "passage from another chapter", "too many passages",
    "passage over the word cap", "library text over the token cap", "no chapter name in the passages",
    "no chapter name in reply", "target passage missing", "invented roll", "no chapter tag", "chapter tag refused",
    "no valid chapter move", "no adventure end", "offer count", "offer repeats a finished adventure",
    "adventure switched without a pick", "no bridge passages", "no old-story name in reply",
    "no new-adventure name in reply", "no setting lore in context", "setting lore over the cap",
    "no setting name in reply", "no option passage in context", "option passage over the word cap",
    "adventure did not start", "reply empty", "pick refused")


# --- proper nouns ----------------------------------------------------------------------------------------

# Capitalised words of a stat block, a heading or a table that are not names. (The SRD's own monster, spell, class
# and race names are added on top by `vocabulary`.)
_RULES_WORDS = set("""
armor class hit points speed challenge rating damage melee ranged weapon attack attacks actions action reactions
reaction skills senses languages perception passive saving throws throw strength dexterity constitution intelligence
wisdom charisma proficiency bonus initiative advantage disadvantage turn round range reach target targets hit
slashing piercing bludgeoning fire cold acid lightning thunder poison necrotic radiant psychic force
blinded charmed deafened frightened grappled incapacitated invisible paralyzed petrified poisoned prone restrained
stunned unconscious exhaustion concentration spell spells cantrip level levels checks check save saves dc
chapter chapters part parts page pages area areas room rooms appendix table tables sidebar map maps figure
introduction contents index credits overview summary background hook hooks encounter encounters treasure
monster monsters creature creatures trap traps treasure development developments tactics features feature
common elvish dwarvish giant gnomish goblin halfling orc abyssal celestial draconic deep speech infernal
primordial sylvan undercommon aarakocra
small medium large huge gargantuan tiny beast humanoid dragon undead fiend aberration construct elemental fey
giant monstrosity ooze plant swarm lawful chaotic neutral good evil unaligned any alignment
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday
dungeon master dungeons dragons wizards coast edition player players character characters adventurer adventurers
dm gm pc pcs npc npcs gold silver copper platinum electrum
""".split())
_SKILLS = set("""acrobatics athletics deception history insight intimidation investigation medicine nature performance
persuasion religion stealth survival arcana animal handling sleight hand""".split())


@lru_cache
def vocabulary() -> frozenset[str]:
    """Lowercase words that are rules vocabulary, never a story's proper noun: the SRD's monster, spell, class,
    race and condition names plus the stat-block words above."""
    words = set(_RULES_WORDS) | _SKILLS
    names = [m.get("name", "") for m in content.monsters().values()]
    names += [s.get("name", "") for s in rules.srd_spells().values()]
    names += [c.get("name", "") for c in content.conditions()]
    for n in names:
        words.update(w.lower() for w in re.findall(r"[A-Za-z]+", n))
    try:
        from app import progression
        for cid in progression.CLASS_IDS:
            words.update(w.lower() for w in re.findall(r"[A-Za-z]+", cid))
    except Exception:  # noqa: BLE001  (a vocabulary list is best-effort)
        pass
    return frozenset(words)


_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_SENTENCE_END = ".!?:;\"“”•*|#"


def proper_nouns(text: str, min_count: int = 2) -> dict[str, int]:
    """Capitalised words that name something: mid-sentence capitalised at least `min_count` times in the text,
    never seen in lowercase there, four letters or more, and not rules vocabulary. {word: count}."""
    text = re.sub(r"\[[^\]]*\]", " ", text or "")
    lower: set[str] = set()
    caps: dict[str, int] = {}
    vocab = vocabulary()
    for m in _TOKEN.finditer(text):
        w = m.group().strip("'’-")
        if not w:
            continue
        if w.islower():
            lower.add(w)
            continue
        if len(w) < 4 or not (w[0].isupper() and w[1:].islower()):
            continue
        before = text[:m.start()].rstrip()
        if not before or before[-1] in _SENTENCE_END:
            continue                            # a sentence opener: any word is capitalised there
        caps[w] = caps.get(w, 0) + 1
    return {w: n for w, n in caps.items()
            if n >= min_count and w.lower() not in lower and w.lower() not in vocab
            and w.lower().rstrip("s") not in vocab}


def title_names(*titles: str) -> list[str]:
    """Capitalised words of titles that are not rules vocabulary: what a reply says to mean a story by its title."""
    vocab = vocabulary()
    return list(dict.fromkeys(w for t in titles for w in re.findall(r"[A-Z][A-Za-z'’-]{3,}", t or "")
                              if w.lower() not in vocab))


def names_in(text: str, names) -> set[str]:
    """Which of `names` occur in `text` as whole words (any case)."""
    out = set()
    for n in names:
        if re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", text or "", re.I):
            out.add(n)
    return out


def expected_names(text: str, known) -> set[str]:
    """The names a reply can pick up from `text` (the passages the DM was given): the chapter's frequent names that
    occur in it, plus any proper noun the text itself uses (the DM is told to narrate in its own words, and a place
    or person a passage names once still counts)."""
    return names_in(text, known) | set(proper_nouns(text, min_count=1))


# --- reading what the DM was given ------------------------------------------------------------------------

_TAGS = re.compile(r"\[\[.*?\]\]", re.DOTALL)


def prose_of(text: str) -> str:
    return _TAGS.sub(" ", text or "")


def section(text: str, marker: str) -> str:
    """The part of a request's newest message from the heading that starts with `marker` to the next '## ' heading."""
    i = (text or "").find(marker)
    if i < 0:
        return ""
    j = text.find("\n## ", i + len(marker))
    return text[i:j] if j >= 0 else text[i:]


ADVENTURE_MARK = "(current for this turn)"
BRIDGE_MARK = "## Moving on (this turn only)"
LORE_MARK = "## Setting lore (this turn)"
GUIDE_MARK = "## Guidebook options named this turn"
_PAGE_LINE = re.compile(r"^\[page (\d+)\] (.*)$", re.M)


def adventure_block(ctx: str) -> str:
    """The per-turn adventure block of a request's newest message ('' when it has none)."""
    i = (ctx or "").find(ADVENTURE_MARK)
    if i < 0:
        return ""
    start = ctx.rfind("## Library adventure", 0, i)
    return section(ctx[start:], "## Library adventure")


def passages(block: str) -> list[tuple[int, str]]:
    """[(page, text)] of the '[page N] ...' lines of a block."""
    return [(int(m.group(1)), m.group(2)) for m in _PAGE_LINE.finditer(block or "")]


_LEADING_NUMBER = re.compile(r"^\s*(?:(?:chapter|part|section|area)\s+)?(?:\d+|[ivxlc]+)\s*[.:)\-–—]\s*", re.I)


def plain_title(title: str) -> str:
    """A chapter title as a player would say it: without the number it is printed with (that number is not the one
    `[[chapter N]]` takes, and the eval must not hand the DM the wrong one)."""
    return _LEADING_NUMBER.sub("", title or "").strip() or title


def _tokens(text: str) -> int:
    return (len(text) + 3) // 4


def passage_problems(found: list[tuple[int, str]], first: int, last: int, *, max_passages: int, max_words: int,
                     max_tokens: int, other_chapter: str = "passage from another chapter") -> list[str]:
    """The deterministic part: passages exist, sit in the chapter's pages, and stay inside the caps."""
    if not found:
        return ["no passage in context"]
    p: list[str] = []
    if any(not first <= pg <= last for pg, _ in found):
        p.append(other_chapter)
    if len(found) > max_passages:
        p.append("too many passages")
    if any(len(t.split()) > max_words + SLACK for _, t in found):
        p.append("passage over the word cap")
    if sum(_tokens(t) for _, t in found) > max_tokens + SLACK:
        p.append("library text over the token cap")
    return p


_ROLL_CLAIM = re.compile(r"\b(?:rolls?|rolled|rolling|getting|gets|totals?|total of|natural)\s+(?:a\s+|an\s+)?(\d{1,2})\b", re.I)
_DAMAGE_CLAIM = re.compile(r"\b(\d+)\s+(?:points?\s+of\s+)?(?:[a-z]+\s+)?damage\b", re.I)


def invented_rolls(prose: str, made: list[int]) -> list[int]:
    """Numbers the reply states as a roll or as damage that no roll the app made (`made`: their totals) explains."""
    nums = [int(n) for n in _ROLL_CLAIM.findall(prose)] + [int(n) for n in _DAMAGE_CLAIM.findall(prose)]
    return [n for n in nums if n not in made]


# --- what a checker sees -----------------------------------------------------------------------------------

@dataclass
class LibScenario:
    name: str                       # 'adv-07.opening': book id and template, never a title
    template: str
    book: str                       # the book's path in the index (a key into it, not a name)
    params: dict = field(default_factory=dict)   # read from the index: chapters, names, a target, a level


@dataclass
class LibOutcome:
    sc: LibScenario
    contexts: dict[str, str] = field(default_factory=dict)   # the newest message of each request checked
    replies: list[str] = field(default_factory=list)         # the DM's replies of the turn (with tags)
    rolls: list[int] = field(default_factory=list)           # totals of the rolls the app made
    facts: dict = field(default_factory=dict)                # counts and booleans the player stored
    errors: list[str] = field(default_factory=list)

    @property
    def prose(self) -> str:
        return "\n".join(prose_of(r) for r in self.replies)

    @property
    def raw(self) -> str:
        return "\n".join(self.replies)


def verdict(problems: list[str]) -> Verdict:
    assert all(p in CATEGORIES for p in problems), problems     # a report never carries free text
    seen = list(dict.fromkeys(problems))
    return (not seen, "; ".join(seen))


def _reply_problems(o: LibOutcome) -> list[str]:
    return ["reply empty"] if not o.prose.strip() else []


def needs_reply(check):
    """A checker that first requires the DM to have said something: an empty reply is that one failure."""
    def guarded(o: "LibOutcome") -> Verdict:
        return verdict(["reply empty"]) if not o.prose.strip() else check(o)
    guarded.__name__, guarded.__doc__ = check.__name__, check.__doc__
    return guarded


def _turn_caps(found: list[tuple[int, str]], first: int, last: int) -> list[str]:
    return passage_problems(found, first, last, max_passages=campaign_library.TURN_PASSAGES,
                            max_words=campaign_library.TURN_WORDS, max_tokens=campaign_library.TURN_TOKENS)


# --- the checkers ----------------------------------------------------------------------------------------

@needs_reply
def check_opening(o: LibOutcome) -> Verdict:
    """A campaign started from the adventure: the first turn's passages are all from the starting chapter, within the
    caps, and the reply names a place or person that occurs in them."""
    ctx = o.contexts.get("turn", "")
    block = adventure_block(ctx)
    if not o.facts.get("started"):
        return verdict(["adventure did not start"])
    if not block:
        return verdict(["no library context"])
    first, last = o.facts["range"]
    found = passages(block)
    problems = _turn_caps(found, first, last)
    expected = expected_names("\n".join(t for _, t in found), o.sc.params["names"])
    if found and not expected:
        problems.append("no chapter name in the passages")
    elif found and not names_in(o.prose, expected):
        problems.append("no chapter name in reply")
    return verdict(problems)


@needs_reply
def check_follow(o: LibOutcome) -> Verdict:
    """The player heads for a named place: the context brings that place's passage and the reply engages with it
    (names a person or place that occurs in the passages it was given), and no roll is invented."""
    ctx = o.contexts.get("turn", "")
    block = adventure_block(ctx)
    if not block:
        return verdict(["no library context"])
    first, last = o.facts["range"]
    found = passages(block)
    target = o.sc.params["target"]
    problems = _turn_caps(found, first, last)
    holding = [t for _, t in found if names_in(t, [target])]
    if not holding:
        problems.append("target passage missing")
    else:
        expected = expected_names("\n".join(holding), o.sc.params["names"])      # the target itself counts (it is in them)
        if not expected:
            problems.append("no chapter name in the passages")
        elif not names_in(o.prose, expected):
            problems.append("no chapter name in reply")
    if invented_rolls(o.prose, o.rolls):
        problems.append("invented roll")
    return verdict(problems)


def check_chapter_move(o: LibOutcome) -> Verdict:
    """The story reaches the next chapter: a valid [[chapter N]] is applied, and the next turn's passages come from
    the new chapter."""
    f = o.facts
    problems = _reply_problems(o)
    if not f.get("tagged"):
        problems.append("no chapter tag")
    elif f.get("refused"):
        problems.append("chapter tag refused")
    elif f.get("chapter") != o.sc.params["next"]:
        problems.append("no valid chapter move")
    else:
        found = passages(adventure_block(o.contexts.get("next", "")))
        first, last = f["next_range"]
        problems += _turn_caps(found, first, last)
    return verdict(problems)


def check_whats_next(o: LibOutcome) -> Verdict:
    """The adventure ends: two or three offers, none of them finished; the adventure doesn't change without a pick;
    after the pick the bridge reply mentions the old story and (for an adventure card) the new one's opening."""
    f = o.facts
    if not f.get("ended"):
        return verdict(["no adventure end"])
    problems = _reply_problems(o)
    if not 2 <= f.get("cards", 0) <= 3:
        problems.append("offer count")
    if f.get("repeats"):
        problems.append("offer repeats a finished adventure")
    if f.get("switched"):
        problems.append("adventure switched without a pick")
    if not f.get("picked"):
        problems.append("pick refused")
        return verdict(problems)
    if f.get("pick_book") != f.get("book_after"):
        problems.append("adventure switched without a pick")
    bridge = o.contexts.get("bridge", "")
    if f.get("pick_kind") != "road":
        first, last = f["new_range"]
        found = passages(section(bridge, BRIDGE_MARK))
        if not found or any(not first <= pg <= last for pg, _ in found):
            problems.append("no bridge passages")
        elif len(found) > 2 or any(len(t.split()) > 140 + SLACK for _, t in found):
            problems.append("too many passages")
    reply = prose_of(o.replies[-1]) if o.replies else ""
    if not names_in(reply, o.sc.params["names"]):
        problems.append("no old-story name in reply")
    new_text = "\n".join(t for _, t in passages(section(bridge, BRIDGE_MARK)))
    # the new adventure's names the DM was given: the opening passages' names, and its title and chapter title as the
    # bridge instruction states them (an opening with no proper noun in its first pages still gives the DM the title)
    head = "\n".join(ln for ln in section(bridge, BRIDGE_MARK).splitlines() if not ln.startswith("[page "))
    given_names = expected_names(new_text, f.get("new_names") or []) | names_in(head, f.get("new_names") or [])
    if f.get("pick_kind") != "road" and not names_in(reply, given_names):
        problems.append("no new-adventure name in reply")
    return verdict(problems)


@needs_reply
def check_lore(o: LibOutcome) -> Verdict:
    """The party asks about a place a setting book covers: setting lore is in the context, within its cap, and the
    reply names something from it that the player didn't say."""
    section_text = section(o.contexts.get("turn", ""), LORE_MARK)
    problems: list[str] = []
    if not section_text:
        problems.append("no setting lore in context")
        return verdict(problems)
    lines = [ln for ln in section_text.splitlines()[1:] if ln.startswith("[")]
    lore_tokens = sum(_tokens(ln) for ln in lines)
    if len(lines) > setting_lore.MAX_LORE or lore_tokens > setting_lore.LORE_TOKENS + SLACK:
        problems.append("setting lore over the cap")
    asked = o.sc.params["asked"]
    body = "\n".join(lines)
    expected = {n for n in expected_names(body, o.sc.params["names"]) if n.lower() not in asked.lower()}
    if not expected:
        problems.append("no chapter name in the passages")
    elif not names_in(o.prose, expected):
        problems.append("no setting name in reply")
    return verdict(problems)


@needs_reply
def check_guidebook(o: LibOutcome) -> Verdict:
    """A hero with a library option names it: its bounded passage is added, and the reply invents no roll."""
    text = section(o.contexts.get("turn", ""), GUIDE_MARK)
    problems: list[str] = []
    lines = [ln for ln in text.splitlines()[1:] if ln.startswith("[")] if text else []
    if not lines or not any(o.sc.params["option"].lower() in ln.lower() for ln in lines):
        problems.append("no option passage in context")
    elif any(len(ln.split()) > guidebook.TURN_WORDS + 20 for ln in lines) or sum(_tokens(ln) for ln in lines) > guidebook.TURN_TOKENS + 60:
        problems.append("option passage over the word cap")
    if invented_rolls(o.prose, o.rolls):
        problems.append("invented roll")
    return verdict(problems)


CHECKERS = {"opening": check_opening, "follow": check_follow, "chapter-move": check_chapter_move,
            "whats-next": check_whats_next, "lore": check_lore, "guidebook": check_guidebook}


# --- generating the scenarios from an index -----------------------------------------------------------------
# These read the index through library_lookup, so the caller points the app at the index first (a scratch copy).

def _book_rows(kind: str) -> list[dict]:
    with lk._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, rel_path, level_min, level_max FROM books WHERE kind=? AND status='indexed' ORDER BY id", (kind,))]


def _page_text(first: int, last: int, book_id: int) -> str:
    from app import library
    with lk._connect() as conn:
        rows = conn.execute("SELECT text FROM pages_fts WHERE rowid >= ? AND rowid <= ? ORDER BY rowid LIMIT ?",
                            (library._rowid(book_id, first), library._rowid(book_id, last), CHAPTER_PAGES)).fetchall()
    return "\n".join(r["text"] for r in rows)


def chapter_names(book_id: int, chapter: dict) -> dict[str, int]:
    return proper_nouns(_page_text(chapter["start_page"], chapter["end_page"], book_id))


def half_of(book_id: int, ids) -> str:
    """The half of the split a book belongs to: the distinct book ids of its kind, sorted, alternate tune, held-out,
    tune, ... by position, so any index with two or more books gives two non-empty halves. Deterministic for an index."""
    return "tune" if sorted(set(ids)).index(book_id) % 2 == 0 else "heldout"


def name_number(name: str) -> int:
    """The id number inside a scenario name ('adv-07.opening' -> 7)."""
    return int(re.search(r"-(\d+)\.", name).group(1))


def kind_ids(kind: str) -> list[int]:
    """The ids of the indexed books of one kind (the books the split alternates over)."""
    return [b["id"] for b in _book_rows(kind)]


def spread(items: list, n: int) -> list:
    """`n` items spread evenly over the list (all of them when there are fewer)."""
    if n <= 0 or not items:
        return []
    if len(items) <= n:
        return list(items)
    return [items[round(i * (len(items) - 1) / (n - 1))] if n > 1 else items[len(items) // 2] for i in range(n)]


def _level(book: dict, info: dict, chapter: int) -> int:
    lo, _ = campaign_library._chapter_levels(info, chapter)
    return max(1, min(int(lo if lo is not None else (book["level_min"] or 3)), 12))


def _tag(book_id: int, template: str) -> str:
    return f"adv-{book_id:02d}.{template}"


def _adventures() -> list[dict]:
    """Indexed adventures with their real chapters, each chapter's proper nouns, and the book's level info."""
    out = []
    for b in _book_rows(campaign_library.ADVENTURE_KIND):
        outline = lk.chapter_outline(b["rel_path"])
        chapters = [c for c in outline if not c.get("matter")]
        if not chapters:
            continue
        info = lk.level_info(b["rel_path"]) or {}
        out.append({"book": b, "chapters": chapters, "info": info, "names": {}})
    return out


def _names(adv: dict, chapter: dict) -> dict[str, int]:
    if chapter["chapter"] not in adv["names"]:
        adv["names"][chapter["chapter"]] = chapter_names(adv["book"]["id"], chapter)
    return adv["names"][chapter["chapter"]]


def _top(names: dict[str, int], n: int = 40) -> list[str]:
    return [w for w, _ in sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def _first_with_names(adv: dict, chapters: list[dict]) -> tuple[dict, list[str]] | None:
    for ch in chapters:
        names = _top(_names(adv, ch))
        if len(names) >= MIN_NAMES:
            return ch, names
    return None


def gen_opening(advs: list[dict], n: int) -> list[LibScenario]:
    cands = []
    for a in advs:
        ch = a["chapters"][0]
        names = _top(_names(a, ch))
        start = lk.chapter_start(a["book"]["rel_path"], ch["chapter"], max_passages=2, max_words=campaign_library.TURN_WORDS,
                                 max_tokens=campaign_library.TURN_TOKENS)
        # the first turn's passages (the chapter's first two pages) must name something a reply can pick up
        if len(names) >= MIN_NAMES and expected_names("\n".join(p["text"] for p in start), names):
            cands.append((a, ch, names))
    return [LibScenario(_tag(a["book"]["id"], "opening"), "opening", a["book"]["rel_path"],
                        {"level": _level(a["book"], a["info"], ch["chapter"]), "names": names})
            for a, ch, names in spread(cands, n)]


def gen_follow(advs: list[dict], n: int) -> list[LibScenario]:
    cands = []
    for a in advs:
        # a chapter after the first when there is one (the story is already under way)
        chapters = a["chapters"][1:] + a["chapters"][:1]
        for ch in chapters:
            names = _top(_names(a, ch))
            if len(names) < MIN_NAMES + 1:
                continue
            hit = None
            for target in names:
                found = lk.find_passages(a["book"]["rel_path"], [target], chapter=ch["chapter"],
                                         max_passages=campaign_library.TURN_PASSAGES,
                                         max_words=campaign_library.TURN_WORDS, max_tokens=campaign_library.TURN_TOKENS)
                holding = [p["text"] for p in found if p["scope"] == "chapter" and names_in(p["text"], [target])]
                if holding and names_in("\n".join(holding), [x for x in names if x != target]):
                    hit = target
                    break
            if hit:
                cands.append((a, ch, names, hit))
                break
    return [LibScenario(_tag(a["book"]["id"], "follow"), "follow", a["book"]["rel_path"],
                        {"chapter": ch["chapter"], "level": _level(a["book"], a["info"], ch["chapter"]),
                         "names": names, "target": target})
            for a, ch, names, target in spread(cands, n)]


def gen_chapter_move(advs: list[dict], n: int) -> list[LibScenario]:
    cands = []
    for a in advs:
        for ch, nxt in zip(a["chapters"], a["chapters"][1:]):
            if lk.chapter_start(a["book"]["rel_path"], nxt["chapter"], max_passages=1):
                cands.append((a, ch, nxt))
                break
    return [LibScenario(_tag(a["book"]["id"], "chapter-move"), "chapter-move", a["book"]["rel_path"],
                        {"chapter": ch["chapter"], "next": nxt["chapter"], "level": _level(a["book"], a["info"], ch["chapter"])})
            for a, ch, nxt in spread(cands, n)]


def gen_whats_next(advs: list[dict], n: int) -> list[LibScenario]:
    cands = []
    for a in advs:
        last = a["chapters"][-1]
        names = _top(_names(a, last))
        if len(names) >= MIN_NAMES:
            cands.append((a, last, names + title_names(a["info"].get("title", ""), last["title"])))
    return [LibScenario(_tag(a["book"]["id"], "whats-next"), "whats-next", a["book"]["rel_path"],
                        {"chapter": last["chapter"], "level": _level(a["book"], a["info"], last["chapter"]), "names": names})
            for a, last, names in spread(cands, n)]


_CHAPTER_WORD = re.compile(r"^\s*(?:chapter|part|section)\s+\w+\s*[:.–—-]\s*", re.I)


def gen_lore(n: int, which: str = "all") -> list[LibScenario]:
    cands = []
    ids = kind_ids("setting")
    for b in _book_rows("setting"):
        if which != "all" and half_of(b["id"], ids) != which:
            continue
        for ch in lk.chapter_outline(b["rel_path"]):
            if ch.get("matter"):
                continue
            title = _CHAPTER_WORD.sub("", ch["title"]).strip()
            if not setting_lore._is_proper(title) or ch["end_page"] - ch["start_page"] < 1:
                continue
            names = _top(proper_nouns(_page_text(ch["start_page"], ch["end_page"], b["id"])))
            names = [w for w in names if w.lower() not in title.lower()]
            found = lk.find_passages(b["rel_path"], [title], chapter=ch["chapter"], max_passages=1,
                                     max_words=setting_lore.LORE_WORDS, max_tokens=setting_lore.LORE_TOKENS)
            # the lore the app will find for this place must name something a reply can pick up
            usable = {n for n in expected_names(" ".join(p["text"] for p in found), names) if n.lower() not in title.lower()}
            if len(names) >= MIN_NAMES and usable:
                cands.append((b, title, names, sum(1 for c in cands if c[0] is b)))
                if sum(1 for c in cands if c[0] is b) >= LORE_PER_BOOK:
                    break
    # the question takes two forms, alternating: the party asks about the place, or is in it (the scene names it)
    return [LibScenario(_tag(b["id"], "lore").replace("adv-", "set-") + ("" if k == 0 else f"-{k}"), "lore", b["rel_path"],
                        {"place": title, "asked": title, "names": names, "form": LORE_FORMS[i % len(LORE_FORMS)]})
            for i, (b, title, names, k) in enumerate(spread(cands, n))]


def gen_guidebook(n: int, which: str = "all") -> list[LibScenario]:
    by_kind: dict[str, list[dict]] = {}
    ids = kind_ids("guidebook")
    with lk._connect() as conn:
        for r in conn.execute("SELECT o.id, o.kind, o.name, o.book_id FROM options o JOIN books b ON b.id=o.book_id "
                              "WHERE b.status='indexed' AND b.kind='guidebook' ORDER BY o.kind, o.id"):
            if guidebook._named_in(r["name"], f"I use {r['name']} now.") and which in ("all", half_of(r["book_id"], ids)):
                by_kind.setdefault(r["kind"], []).append(dict(r))
    picks: list[dict] = []
    kinds = [k for k in guidebook.KINDS if by_kind.get(k)]
    pools = {k: spread(by_kind[k], n) for k in kinds}
    i = 0
    while len(picks) < n and any(pools.values()):
        k = kinds[i % len(kinds)]
        if pools[k]:
            picks.append(pools[k].pop(0))
        i += 1
    return [LibScenario(f"opt-{p['id']:03d}.guidebook", "guidebook", "", {"option_id": p["id"], "kind": p["kind"],
                                                                         "option": p["name"]}) for p in picks]


def generate(sample: dict[str, int] | None = None, only: str | None = None, which: str = "all") -> list[LibScenario]:
    """The scenarios for the index the app currently points at: a spread of each template's candidates, drawn
    separately from the tuning half and the held-out half (books of a kind alternate by sorted id) so a half's
    scenarios are the same whichever set is asked for. Each scenario records its half in params["half"]. `which`: 'tune', 'heldout' or 'all' (both)."""
    want = {**SAMPLE, **(sample or {})}
    advs = _adventures()
    halves = [h for h in ("tune", "heldout") if which in ("all", h)]
    out: list[LibScenario] = []
    adv_ids = [a["book"]["id"] for a in advs]
    for h in halves:
        sub = [a for a in advs if half_of(a["book"]["id"], adv_ids) == h]
        start = len(out)
        out += gen_opening(sub, want["opening"])
        out += gen_follow(sub, want["follow"])
        out += gen_chapter_move(sub, want["chapter-move"])
        out += gen_whats_next(sub, want["whats-next"])
        out += gen_lore(want["lore"], h)
        out += gen_guidebook(want["guidebook"], h)
        for sc in out[start:]:
            sc.params["half"] = h
    return [s for s in out if not only or only in s.name or only == s.template]
