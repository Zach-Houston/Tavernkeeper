# AI-DnD

A local web app where a local LLM runs as your **Dungeon Master** for D&D 5th Edition campaigns. It's in the spirit of SillyTavern, but built for one job: the model is always the DM, and the app handles the game mechanics.

- **Local models via Ollama**: the default model is `gemma4:31b`. Any installed Ollama model can be picked in Settings.
- **The app rolls the dice.** The DM asks for a check, save or attack, and you click to roll it using your character sheet's modifiers. Monster attacks and damage are rolled by the app too, and the DM narrates from the real results. The model never invents a roll.
- **The character sheet keeps itself up to date.** The DM tags damage, healing, items, gold, conditions, XP and level-ups as they happen, and a quick bookkeeping check after each turn catches item and gold changes the DM forgot to tag.
- **Long-term memory**: older play is automatically condensed into a chronicle the DM reads every turn, so long campaigns stay coherent past the context window.
- **A DM with a plan**: a hidden notebook records the truth behind every thread and hint the DM introduces, what villains are doing off-screen, countdown clocks and the in-game time, so reveals match what was foreshadowed.
- **Campaign generator**: describe a premise and the model designs an original setting, two to four interlocking plot threads with clues, NPCs with secrets, a bestiary and the DM's starting notebook in about 30 seconds.
- **5e rules built in**: a rules summary, all 15 conditions and a 23-creature bestiary from the SRD 5.1 go into the DM's prompt, so it runs monsters with real stat blocks.
- **Multiple campaigns**: each campaign has its own history, character sheet, setting, DM secrets, notebook, chronicle and pinned notes.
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
- Changes to your sheet appear as chips under the DM's message (for example "−5 HP slashing" or "Lost Bram's letter") and apply to the Character tab immediately. You can still edit the sheet by hand at any time.
- **Regenerate** discards the DM's latest response and generates a new one. **Rewind here** deletes a message and everything after it. Both also undo any sheet changes and chronicle updates from the deleted messages.
- The **Chronicle** on the Campaign tab fills in automatically as the campaign grows. You can correct it, or click **Condense now** to summarize immediately. A divider in the chat marks where the chronicle takes over.
- **New campaign → Generate from a premise** designs a campaign for you. It starts with a default character, so fill in the Character tab before you begin.
- The **DM notebook** is on the Campaign tab behind the spoiler toggle. You can read or edit it, but it's more fun not to.
- Use **Pinned notes** on the Campaign tab for anything the DM must never forget, such as house rules or your character's goals.

### The dice protocol

The DM writes tags that the app turns into real rolls:

| Tag | Who rolls |
| --- | --- |
| `[[check Perception DC 15]]`, `[[check Initiative]]` | Player (button) |
| `[[save Dexterity DC 13]]`, `[[save Death]]` | Player (button) |
| `[[attack Longsword AC 13]]` | Player (button); damage is rolled on a hit and doubled on a crit |
| `[[roll 1d20+4 \| Goblin attack vs AC 18]]` | The app, automatically; the DM then continues from the result |

If the model starts narrating the outcome after a tag, the app cuts it off so the DM can't decide a result before the dice do.

### Character sheet tags

The DM writes these inline. They don't pause the story:

| Tag | Effect |
| --- | --- |
| `[[damage 7 slashing]]`, `[[heal 5]]`, `[[temp hp 5]]` | HP (temp HP absorbs damage first; 0 HP adds Unconscious) |
| `[[item add Arrows x20]]`, `[[item remove Bram's letter]]` | Inventory, with quantities like `Torches (10)` |
| `[[gold +25]]`, `[[gold -5 sp]]` | Money |
| `[[condition add Poisoned]]`, `[[condition remove Poisoned]]` | Conditions |
| `[[xp 50]]`, `[[level up]]` | XP, and automatic level-ups at the 5e thresholds (+ average hit die + CON to max HP) |
| `[[set strength 17]]`, `[[set ac +1]]`, `[[set max hp 20]]` | Lasting stat changes |

After each turn, the **bookkeeper** sends the exchange and your sheet to the model in a short structured call and applies any item, gold or condition change the DM narrated but didn't tag. Its changes are deduplicated against the DM's own tags, and it never touches HP, XP or stats. Turn it off in Settings if you prefer.

### Memory

The DM always sees the campaign setting, its secrets, your pinned notes, the chronicle, your current sheet, and the most recent messages word for word. When those recent messages fill about 60% of the room left in the context window, the oldest ones are summarized into the chronicle, leaving about 30% as verbatim history. The chronicle keeps sections for the story so far, people, places, quests and leads, and promises, debts and items. Each summary is saved as a snapshot, so rewinding past one restores the previous chronicle.

### The DM notebook

The model has no memory between turns, so anything the DM improvises (a stranger watching you, a strange noise, a rumor) has no truth behind it until someone writes one down. After each DM turn, a short structured call (the "keeper") reads the exchange and records a small diff in the notebook:

- **Threads**: every open thread, its hidden truth, how it links to others, and its next beat
- **Foreshadowing**: the decided truth behind anything unexplained the hero noticed, and its intended payoff
- **Off-screen**: what villains and key NPCs are doing right now
- **Clocks**: countdowns to what happens if the hero does nothing, advanced as in-game time passes
- **Time**: the in-game day and time of day

The DM reads the notebook every turn and treats it as newer than the original secrets. The keeper takes 2 to 3 seconds and runs in the background while you read, and your next turn waits for it if needed. Notebook versions roll back with Rewind and Regenerate like the chronicle. The sample campaign ships with a starting notebook; generated campaigns get one from the generator. Turn the notebook off in Settings if you prefer.

## Layout

```
backend/app/
  main.py         FastAPI routes; serves the built frontend
  engine.py       Turn loop: stream DM, roll its dice, chain until the player acts
  prompts.py      DM system prompt: role, tag protocols, rules, setting, chronicle, bestiary, sheet
  rolls.py        Roll-tag parsing and resolution against the character sheet
  state.py        Character sheet tags (damage, items, gold, conditions, XP, stats)
  bookkeeper.py   Post-turn check for sheet changes the DM forgot to tag
  memory.py       Chronicle: summarizes older messages into long-term memory
  notebook.py     DM notebook: format, and the post-turn keeper that updates it
  generator.py    Campaign generator: premise to setting, plot, notebook and opening
  dice.py         Dice expression parser (2d6+3, 2d20kh1, ...)
  character.py    5e character model and modifier math
  db.py           SQLite storage
  content/srd/    5e SRD 5.1 rules, conditions and monsters
  content/campaigns/briarhollow/   Sample campaign
frontend/src/     React + TypeScript UI
```

## Roadmap

- Retrieve relevant lore with embeddings for very long campaigns, beyond the single chronicle
- Combat tracker: initiative order and monster HP on screen
- A check on every reply that the DM hasn't spoken or acted for the player character
- Character creation wizard (races, classes, spells from the SRD)

## License notes

Rules text, conditions and creature stat blocks are condensed from the System Reference Document 5.1 by Wizards of the Coast LLC, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode). See [backend/app/content/srd/LICENSE-SRD.md](backend/app/content/srd/LICENSE-SRD.md). The sample campaign and its setting are original.
