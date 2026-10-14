# AI-DnD

A local web app where a local LLM runs as your **Dungeon Master** for D&D 5th Edition campaigns. It's in the spirit of SillyTavern, but built for one job: the model is always the DM, and the app handles the game mechanics.

- **Local models via Ollama**: the default model is `gemma4:31b`. Any installed Ollama model can be picked in Settings.
- **The app rolls the dice.** The DM asks for a check, save or attack, and you click to roll it using your character sheet's modifiers. Monster attacks and damage are rolled by the app too, and the DM narrates from the real results. The model never invents a roll.
- **5e rules built in**: a rules summary, all 15 conditions and a 23-creature bestiary from the SRD 5.1 go into the DM's prompt, so it runs monsters with real stat blocks.
- **Multiple campaigns**: each campaign has its own history, character sheet, setting, DM secrets and story-so-far journal.
- **Sample campaign**: *Shadows over Briarhollow*, a solo starter adventure with a ready-to-play level 1 fighter.

## Requirements

- [Ollama](https://ollama.com) running locally (default `http://localhost:11434`)
- The model pulled: `ollama pull gemma4:31b`
- Python 3.11+ and Node.js 18+

## Run it

```powershell
.\run.ps1
```

Then open http://localhost:8000. The first run creates `backend\.venv` and builds the frontend. Run `.\run.ps1 -Build` after changing frontend code.

Campaign data is saved in `data\aidnd.sqlite3`. Set the `AIDND_DATA_DIR` environment variable to store it somewhere else.

### Development

The backend auto-reloads and Vite gives live reload, proxying `/api` to the backend:

```powershell
cd backend; .\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
cd frontend; npm run dev        # http://localhost:5173
cd backend; .\.venv\Scripts\python -m pytest
```

## How it plays

- Type what your character does and press Enter. Text in parentheses or starting with `OOC` is treated as an out-of-character question.
- When the DM calls for a roll, a **Roll** button appears with your modifier. The DC is hidden until you roll.
- Roll freely with the dice tray or `/roll 2d6+3`.
- **Regenerate** discards the DM's latest response and generates a new one. **Rewind here** deletes a message and everything after it.
- Track HP and conditions on the Character tab; the DM sees your current sheet every turn.
- Keep the **Story so far** journal on the Campaign tab updated in long campaigns. The DM always reads it, even after old messages scroll out of its context window.

### The dice protocol

The DM writes tags that the app turns into real rolls:

| Tag | Who rolls |
| --- | --- |
| `[[check Perception DC 15]]`, `[[check Initiative]]` | Player (button) |
| `[[save Dexterity DC 13]]`, `[[save Death]]` | Player (button) |
| `[[attack Longsword AC 13]]` | Player (button); damage is rolled on a hit and doubled on a crit |
| `[[roll 1d20+4 \| Goblin attack vs AC 18]]` | The app, automatically; the DM then continues from the result |

If the model starts narrating the outcome after a tag, the app cuts it off so the DM can't decide a result before the dice do.

## Layout

```
backend/app/
  main.py         FastAPI routes; serves the built frontend
  engine.py       Turn loop: stream DM, roll its dice, chain until the player acts
  prompts.py      DM system prompt: role, dice protocol, rules, setting, bestiary, sheet
  rolls.py        Roll-tag parsing and resolution against the character sheet
  dice.py         Dice expression parser (2d6+3, 2d20kh1, ...)
  character.py    5e character model and modifier math
  db.py           SQLite storage
  content/srd/    5e SRD 5.1 rules, conditions and monsters
  content/campaigns/briarhollow/   Sample campaign
frontend/src/     React + TypeScript UI
```

## Roadmap

- Automatic memory: summarize older sessions into the journal and retrieve relevant lore with embeddings
- Track state from the DM's narration (HP changes, conditions, inventory, initiative order)
- A check on every reply that the DM hasn't spoken or acted for the player character
- Character creation wizard (races, classes, spells from the SRD)

## License notes

Rules text, conditions and creature stat blocks are condensed from the System Reference Document 5.1 by Wizards of the Coast LLC, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode). See [backend/app/content/srd/LICENSE-SRD.md](backend/app/content/srd/LICENSE-SRD.md). The sample campaign and its setting are original.
