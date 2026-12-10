"""Bundled 5e SRD reference data and campaign templates."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from .character import Character

CONTENT_DIR = Path(__file__).parent / "content"
SRD_DIR = CONTENT_DIR / "srd"
CAMPAIGNS_DIR = CONTENT_DIR / "campaigns"

BLANK_TEMPLATE_ID = "blank"


@lru_cache
def monsters() -> dict[str, dict]:
    data = json.loads((SRD_DIR / "monsters.json").read_text(encoding="utf-8"))
    return {m["id"]: m for m in data}


@lru_cache
def conditions() -> list[dict]:
    return json.loads((SRD_DIR / "conditions.json").read_text(encoding="utf-8"))


@lru_cache
def rules_reference() -> str:
    return (SRD_DIR / "rules.md").read_text(encoding="utf-8").strip()


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def list_templates() -> list[dict]:
    templates = [{
        "id": BLANK_TEMPLATE_ID,
        "name": "Blank campaign",
        "description": "No setting yet. The DM improvises a classic high-fantasy world; fill in the setting and character to steer it.",
    }]
    for d in sorted(p for p in CAMPAIGNS_DIR.iterdir() if p.is_dir()):
        meta = json.loads((d / "campaign.json").read_text(encoding="utf-8"))
        hero = Character.model_validate(meta["character"]).dump() if meta.get("character") else None
        templates.append({"id": d.name, "name": meta["name"], "description": meta.get("description", ""), "hero": hero})
    return templates


MAX_BACKSTORY = 2000


def parse_hero(data: dict | None) -> Character | None:
    """The hero a new campaign is created with (a full sheet from the wizard); None when the caller sent none.
    Raises ValueError with a readable message when it isn't a valid sheet."""
    if data is None:
        return None
    try:
        hero = Character.model_validate(data)
    except Exception as e:  # pydantic's ValidationError or a malformed value
        raise ValueError(f"That character sheet isn't valid: {str(e).splitlines()[0] if str(e) else e}") from e
    if not hero.name.strip():
        raise ValueError("The character needs a name.")
    if len(hero.backstory) > MAX_BACKSTORY:
        raise ValueError(f"The backstory is too long (at most {MAX_BACKSTORY} characters).")
    return hero


def _swap_name(text: str, old: str, new: str) -> str:
    """Replace the old hero's full name, then their first name, with the new hero's name (whole words only)."""
    if not text or not old.strip() or old == new:
        return text
    short = new.split()[0] if len(new.split()) <= 2 else new
    text = re.sub(rf"(?<!\w){re.escape(old)}(?!\w)", lambda m: new, text)
    first = old.split()[0]
    if first != old and len(first) > 2:
        text = re.sub(rf"(?<!\w){re.escape(first)}(?!\w)", lambda m: short, text)
    return text


_HERO_TEXT_FIELDS = ("description", "setting", "dm_notes", "opening", "notebook", "codex")


def apply_hero(fields: dict, hero: Character | None) -> dict:
    """Give campaign `fields` (from load_template) the player's hero. A template written around its own hero gets
    that hero's name swapped for the new one in its text, plus one DM note when the hero is a different one."""
    if hero is None:
        return fields
    old = Character.model_validate(fields["character"]) if fields.get("character") else None
    written = fields.get("template_id") not in (None, BLANK_TEMPLATE_ID) and old is not None
    fields["character"] = hero.dump()
    if not written:
        if fields.get("template_id") == BLANK_TEMPLATE_ID:
            who = f"{hero.name}, a {hero.race} {hero.char_class}" + (f" ({hero.background})" if hero.background else "")
            fields["opening"] = (f"Open with a short, vivid scene that drops {who} into a classic 5e fantasy adventure "
                                 "hook" + (", tied to the backstory on the sheet" if hero.backstory else "")
                                 + ". End by asking what they do.")
        return fields
    if old.name != hero.name:
        for key in _HERO_TEXT_FIELDS:
            if fields.get(key):
                fields[key] = _swap_name(fields[key], old.name, hero.name)
    if (old.name, old.race, old.char_class) != (hero.name, hero.race, hero.char_class):
        note = (f"Hero note: this story's hook was written for {old.name}, a {old.race} {old.char_class}. "
                f"The player is playing {hero.name}, a {hero.race} {hero.char_class}, so the hook should be tied to "
                f"{hero.name}'s own backstory (on the sheet), not {old.name}'s. Where the notes say {hero.name}, they "
                f"mean the player's hero; follow the sheet for the hero's species, class and pronouns.")
        fields["dm_notes"] = (fields.get("dm_notes", "").rstrip() + "\n\n" + note).strip()
    return fields


def load_template(template_id: str, hero: Character | None = None) -> dict:
    """Returns campaign fields ready for db.create_campaign; `hero` (the player's built character) replaces the
    template's own (see apply_hero)."""
    return apply_hero(_load_template(template_id), hero)


def _load_template(template_id: str) -> dict:
    if template_id == BLANK_TEMPLATE_ID:
        return {
            "name": "New Campaign",
            "description": "",
            "setting": "",
            "dm_notes": "",
            "journal": "",
            "opening": (
                "Open with a short, vivid scene that drops the character into a classic 5e "
                "fantasy adventure hook. End by asking what they do."
            ),
            "monsters": [],
            "character": Character().dump(),
            "template_id": BLANK_TEMPLATE_ID,
        }
    if not re.fullmatch(r"[a-z0-9_-]+", template_id):
        raise KeyError(template_id)
    d = CAMPAIGNS_DIR / template_id
    if not (d / "campaign.json").exists():
        raise KeyError(template_id)
    meta = json.loads((d / "campaign.json").read_text(encoding="utf-8"))
    return {
        "name": meta["name"],
        "description": meta.get("description", ""),
        "setting": _read(d / "setting.md"),
        "dm_notes": _read(d / "dm_notes.md"),
        "journal": "",
        "opening": _read(d / "opening.md"),
        "notebook": _read(d / "notebook.md"),
        "codex": _read(d / "codex.md"),
        "monsters": meta.get("monsters", []),
        "character": Character.model_validate(meta["character"]).dump(),
        "template_id": template_id,
    }
