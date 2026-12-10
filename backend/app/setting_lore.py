"""Setting-book lore for the places in play.

Each DM turn the app collects the named places in play (the scene's place, the map area the hero stands in,
proper names in the campaign's setting text and in the player's latest message) and, for each one a setting
book (kind `setting` in the library) really covers, adds one short passage to the per-turn block, the same
never-stored way as the adventure passages (see `campaign_library.turn_block`). Works for every campaign.

A setting book "covers" a place only when the name is strict enough: a proper noun of 1 to 4 words (every
significant word capitalised, never a generic place word like "tavern", "road" or "Forest") that is either
the title of a chapter of the book, or appears, capitalised, on at least PAGES_NEEDED pages of one book
(a single word must also occur mid-sentence, so a capitalised sentence opener doesn't count).

Bounds: at most MAX_LORE passages of LORE_WORDS words, under LORE_TOKENS estimated tokens together.
Library text never leaves this machine (`library_lookup.library_allowed`), is never logged and is never
stored: the API and the Campaign tab get book titles, section titles and page numbers only.
"""

from __future__ import annotations

import logging
import re
import sqlite3

from . import library, library_lookup as lk, maps, scene

log = logging.getLogger(__name__)

MAX_LORE = 2
LORE_WORDS = 110
LORE_TOKENS = 360
PAGES_NEEDED = 3
MAX_WORDS_IN_NAME = 4
MAX_CANDIDATES = 24            # names tried per turn (each is a cheap indexed lookup)
MAX_SETTING_NAMES = 8
MAX_FTS_ROWS = 60              # rows read per name and book: enough to find PAGES_NEEDED real pages, never the whole book

_CONNECT = r"(?:of|the|de|del|la|le|on|upon|in|at)"          # never "and": it would join two names into one
_WORD = r"[A-Z][\w'’-]*"
_RUN = re.compile(rf"{_WORD}(?:\s+(?:{_CONNECT}\s+)*{_WORD})*")
_CONNECTORS = {"of", "the", "de", "del", "la", "le", "on", "upon", "in", "at"}

# Words that name a kind of place or a common thing, not a place: a name made only of these never counts.
_GENERIC = {
    "tavern", "inn", "road", "street", "lane", "path", "trail", "forest", "woods", "wood", "village", "town", "city",
    "castle", "keep", "tower", "temple", "shrine", "cave", "caves", "cavern", "dungeon", "crypt", "tomb", "mine",
    "river", "lake", "sea", "ocean", "mountain", "mountains", "hill", "hills", "valley", "swamp", "marsh", "desert",
    "plains", "field", "fields", "farm", "mill", "market", "square", "gate", "bridge", "harbour", "harbor", "port",
    "dock", "docks", "room", "hall", "cellar", "bar", "shop", "store", "house", "home", "camp", "ruins", "ruin",
    "common", "north", "south", "east", "west", "northern", "southern", "eastern", "western", "old", "new", "great",
    "dark", "main", "upper", "lower", "inner", "outer", "front", "back", "door", "stairs", "stair", "yard", "garden",
    "island", "coast", "kingdom", "realm", "land", "lands", "region", "area", "place", "world", "introduction",
    "chapter", "appendix", "contents", "index", "credits", "preface", "foreword",
    "you", "your", "what", "where", "when", "then", "there", "here", "this", "that", "they", "she", "he", "we", "yes",
    "no", "please", "okay", "ok", "let", "maybe", "also", "but", "and", "after", "before", "now", "first", "next",
    # words that open a sentence in a player's message
    "look", "looks", "could", "would", "should", "can", "may", "might", "will", "shall", "must", "do", "does", "did",
    "let's", "lets", "i'll", "i'd", "i'm", "we'll", "we're", "we'd", "who", "why", "how", "which", "while", "with",
    "from", "into", "onto", "inside", "outside", "over", "under", "about", "around", "through", "toward", "towards",
    "go", "going", "walk", "ride", "head", "move", "run", "take", "talk", "ask", "tell", "say", "try", "use", "open",
    "close", "search", "check", "attack", "cast", "roll", "climb", "listen", "wait", "rest", "sneak", "follow",
    "continue", "keep", "so", "if", "or", "as", "at", "on", "in", "for", "to", "of", "my", "our", "his", "her", "its",
    "their", "some", "any", "all", "one", "two", "three", "just", "still", "again", "ok", "sure", "thanks", "hello",
    # skills, abilities, spells and topic words: a rules term is not a place, whatever a book's chapters are called
    "arcana", "athletics", "acrobatics", "deception", "history", "insight", "intimidation", "investigation",
    "medicine", "nature", "perception", "performance", "persuasion", "religion", "stealth", "survival",
    "animal", "handling", "sleight", "strength", "dexterity", "constitution", "intelligence", "wisdom",
    "charisma", "magic", "missile", "spell", "spells", "bolt", "cure", "wounds", "gods", "god",
    "factions", "faction", "lore", "legends", "legend", "myths", "myth", "geography", "culture", "cultures",
    "economy", "politics", "government", "races", "classes", "monsters", "creatures", "npcs", "rumors", "rumours",
    "adventure", "adventures", "history", "timeline", "calendar", "language", "languages", "religions", "deities",
    "pantheon", "organizations", "organisations", "guilds", "technology", "warfare",
}


def _words(name: str) -> list[str]:
    return re.findall(r"[\w'’-]+", name)


def _significant(name: str) -> list[str]:
    return [w for w in _words(name) if w.lower() not in _CONNECTORS]


def _key(name: str) -> str:
    return " ".join(w.lower() for w in _words(name))


def _is_proper(name: str) -> bool:
    """1 to 4 words, every significant word capitalised, at least one that isn't a generic place word."""
    sig = _significant(name)
    if not sig or len(_words(name)) > MAX_WORDS_IN_NAME or len(name) < 4:
        return False
    if not all(w[:1].isupper() for w in sig):
        return False
    return any(w.lower() not in _GENERIC and len(w) > 2 for w in sig)


def _names_in(text: str) -> list[str]:
    """Candidate proper names in free text: every capitalised run, plus its shorter sub-runs (so
    'Then Brindlemarch' also yields 'Brindlemarch'), longest first."""
    out: list[str] = []
    for run in _RUN.findall(re.sub(r"\[[^\]]*\]", " ", text or "")):
        ws = _words(run)
        for size in range(min(len(ws), MAX_WORDS_IN_NAME), 0, -1):
            for i in range(len(ws) - size + 1):
                sub = ws[i:i + size]
                if sub[0].lower() in _CONNECTORS or sub[-1].lower() in _CONNECTORS:
                    continue
                name = " ".join(sub)
                if _is_proper(name) and _key(name) not in {_key(x) for x in out}:
                    out.append(name)
    return out


def candidates(campaign: dict, history: list[dict]) -> list[str]:
    """The named places in play this turn, in priority order, without duplicates: the scene's place, the
    map area the hero stands in, the names in the player's latest message, then (only as a fallback, for the
    slots left over) the names in the campaign's setting text."""
    return [n for n, _ in _ranked(campaign, history)]


def _ranked(campaign: dict, history: list[dict]) -> list[tuple[str, bool]]:
    """(name, trusted): a name from the scene or the map is trusted (the app put it there); one from free
    text is not (a one-word name must then pass the page-count rule even if a chapter has that title)."""
    out: list[tuple[str, bool]] = []
    seen: set[str] = set()

    def add(name: str, trusted: bool) -> None:
        if name and _is_proper(name) and _key(name) not in seen:
            seen.add(_key(name))
            out.append((name.strip(), trusted))

    here = scene.parse(campaign.get("atlas") or "")["scene"]
    loc = (here.get("location") or "").strip()
    for part in [loc] + re.split(r"\s*[,;:–—]\s*|\s+-\s+", loc):
        add(part, True)
    layout = campaign.get("layout")
    if layout and not maps.is_empty(layout):
        hero = maps.hero(layout, (campaign.get("character") or {}).get("name", ""))
        area = maps.area_at(layout, hero["x"], hero["y"]) if hero else None
        if area:
            add((area.get("name") or "").strip(), True)
    latest = next((m["content"] for m in reversed(history) if m["role"] == "player"), "")
    for n in _names_in(latest):
        add(n, False)
    for n in _names_in(campaign.get("setting") or "")[:MAX_SETTING_NAMES]:
        add(n, False)
    return out[:MAX_CANDIDATES]


# --- does a setting book cover this name? ---------------------------------------------------------------

def _norm_title(title: str) -> str:
    t = re.sub(r"^\s*(?:chapter|part|section)\s+\w+\s*[:.–—-]\s*", "", title or "", flags=re.I)
    t = re.sub(r"^(?:the|a|an)\s+", "", t.strip(), flags=re.I)
    return _key(t)


def _phrase(name: str) -> str:
    return '"' + re.sub(r"[^\w\s'-]", " ", name).replace('"', "").strip() + '"'


def _cover(conn: sqlite3.Connection, books: list[sqlite3.Row], chapters: dict[int, list[sqlite3.Row]],
           name: str, trusted: bool = True) -> dict | None:
    """{book, path, chapter (index or None), pages} for the best setting book covering `name`, else None.
    A chapter with the name's title covers it at once, unless the name is a single word that did not come from
    the scene or the map (`trusted`): "History" or "Magic" in a player's message must pass the page rule too."""
    want = _norm_title(name)
    best: dict | None = None
    single = len(_words(name)) == 1
    pattern = re.compile(r"(?<![\w'’])" + re.escape(name) + r"(?![\w])")
    mid = re.compile(r"(?<=[a-z,;]) " + re.escape(name) + r"(?![\w])")
    for b in books:
        ch = next((c for c in chapters.get(b["id"], []) if _norm_title(c["title"]) == want), None)
        if ch is not None and (trusted or not single):
            return {"book": b["title"], "path": b["rel_path"], "chapter": ch["idx"], "pages": 0}
        pages = 0
        try:
            cur = conn.execute(
                "SELECT text FROM pages_fts WHERE pages_fts MATCH ? AND rowid >= ? AND rowid <= ? LIMIT %d" % MAX_FTS_ROWS,
                (_phrase(name), library._rowid(b["id"], 1), library._rowid(b["id"], b["pages"] or 1)))
            for r in cur:            # one row at a time, and stop as soon as the book has covered the name
                t = " ".join(r["text"].split())
                if pattern.search(t) and (not single or mid.search(t)):
                    pages += 1
                    if pages >= PAGES_NEEDED:
                        break
        except sqlite3.OperationalError:
            continue
        if pages >= PAGES_NEEDED and (best is None or pages > best["pages"]):
            best = {"book": b["title"], "path": b["rel_path"], "chapter": None, "pages": pages}
    return best


def _short(title: str) -> str:
    title = " ".join((title or "").split())
    if len(title) <= 28:
        return title
    return "".join(w[0].upper() for w in title.split() if w[:1].isalnum())[:8] or title[:28]


# --- the per-turn block ------------------------------------------------------------------------------------

INSTRUCTION = ("## Setting lore (this turn)\n"
               "The player's setting books cover these places (each passage starts with the place's name). This is the "
               "setting's established lore: when the party is in one of these places or asks about it, build your "
               "answer on its passage, with the people, places and things the passage names, by the names it gives "
               "them. Never invent a name for something the passage names, and never rename the place: name the place "
               "and at least one of those names. Write a full answer, not a one-liner. The passages are background for "
               "you alone: narrate in your own words, never read or quote them aloud. The campaign's own facts (the "
               "notebook, and what has already happened at the table) win over the books wherever they conflict.")


def lore_block(campaign: dict, history: list[dict], settings: dict | None = None, covered: str = "") -> dict | None:
    """{"text", "used": [{book, title, page}]} for this turn, or None when no setting book covers a place in
    play, the library is off for this machine, or there is no library. `covered` is the text the adventure
    already gave this turn: a place it mentions is skipped."""
    if not lk.library_allowed(settings) or not library.index_path().exists():
        return None
    ranked = _ranked(campaign, history)
    if not ranked:
        return None
    try:
        return _lore_block(ranked, settings, covered)
    except sqlite3.Error:        # the index is busy (it is being rebuilt): no lore this turn, the turn goes on
        log.warning("Library index unavailable for setting lore", exc_info=True)
        return None


def _already_in(name: str, covered: str) -> bool:
    """Is the place named in the adventure passages the DM already got this turn (whole words only)?"""
    return bool(covered) and re.search(r"(?<![\w'’])" + re.escape(name) + r"(?![\w'’])", covered, re.I) is not None


def _lore_block(ranked: list[tuple[str, bool]], settings: dict | None, covered: str) -> dict | None:
    parts: list[str] = []
    used: list[dict] = []
    used_names: list[str] = []
    seen_pages: set[tuple[str, int]] = set()
    budget = LORE_TOKENS
    with lk._connect() as conn:
        books = conn.execute("SELECT * FROM books WHERE status='indexed' AND kind='setting' "
                             "ORDER BY rel_path").fetchall()
        if not books:
            return None
        chapters: dict[int, list[sqlite3.Row]] = {}
        for c in conn.execute("SELECT * FROM chapters WHERE book_id IN (%s) ORDER BY idx"
                              % ",".join(str(b["id"]) for b in books)).fetchall():
            chapters.setdefault(c["book_id"], []).append(c)
        done: list[str] = []
        for name, trusted in ranked:
            if len(used) >= MAX_LORE or budget < 60:
                break
            k = _key(name)
            if any(k in d for d in done) or _already_in(name, covered):
                continue
            hit = _cover(conn, books, chapters, name, trusted)
            if hit is None:
                continue
            found = lk.find_passages(hit["path"], [name], chapter=hit["chapter"], max_passages=1,
                                     max_words=LORE_WORDS, max_tokens=min(budget, LORE_TOKENS // MAX_LORE + 40),
                                     settings=settings)
            if not found or (hit["path"], found[0]["page"]) in seen_pages:
                continue
            p = found[0]
            seen_pages.add((hit["path"], p["page"]))
            done.append(k)
            budget -= lk._tokens(p["text"])
            parts.append(f"[{name} – page {p['page']}] {p['text']}")
            used_names.append(name)
            used.append({"book": _short(hit["book"]), "title": p["chapter_title"] or "", "page": p["page"]})
    if not parts:
        return None
    from . import campaign_library       # local: that module imports this one
    place_words = {w.lower() for n, _ in ranked for w in _words(n)}
    names = [n for n in campaign_library.passage_names("\n".join(re.sub(r"^\[[^\]]*\]", "", p) for p in parts), 10)
             if n.lower() not in place_words][:5]
    # last in the block (so last in the turn's message): the freshest text the DM reads is the one it follows
    where = ", ".join(used_names)
    tail = ("\nOther names these passages use: " + ", ".join(names) + ".") if names else ""
    if names:
        tail += (f"\nIn this reply, name {where} and use at least {'two' if len(names) > 1 else 'one'} of the names "
                 "given above, in your own words; invent no other names for what the passages name.")
    else:
        tail += f"\nIn this reply, name {where} in your own words; invent no other names for what the passages name."
    return {"text": INSTRUCTION + "\n" + "\n".join(parts) + tail, "used": used}


def add_to(block: dict | None, campaign: dict, history: list[dict], settings: dict | None = None) -> dict | None:
    """The turn block with this turn's lore added (under a "lore" key, titles and pages only), or the lore
    alone when the campaign follows no library adventure."""
    lore = lore_block(campaign, history, settings, (block or {}).get("passages", ""))
    if lore is None:
        return block
    if block is None:
        return {"text": lore["text"], "used": [], "state": "none", "lore": lore["used"]}
    return {**block, "text": block["text"] + "\n\n" + lore["text"], "lore": lore["used"]}
