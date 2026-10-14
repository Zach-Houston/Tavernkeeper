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
        templates.append({"id": d.name, "name": meta["name"], "description": meta.get("description", "")})
    return templates


def load_template(template_id: str) -> dict:
    """Returns campaign fields ready for db.create_campaign."""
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
