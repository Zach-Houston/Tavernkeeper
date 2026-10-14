# AI-DnD

A local web app where a local LLM runs as your **Dungeon Master** for D&D 5th Edition campaigns. It's in the spirit of SillyTavern, but built for one job: the model is always the DM, and the app handles the game mechanics.

- **Local models via Ollama**: the default model is `gemma4:31b`. Any installed Ollama model can be picked in Settings.
- **The app rolls the dice.** The DM asks for a check, save or attack, and you click to roll it using your character sheet's modifiers. Monster attacks and damage are rolled by the app too, and the DM narrates from the real results. The model never invents a roll.
- **The character sheet keeps itself up to date.** The DM tags damage, healing, items, gold, conditions, XP and level-ups as they happen, and a quick bookkeeping check after each turn catches item and gold changes the DM forgot to tag.
- **Long-term memory**: older play is condensed into a chronicle, old moments are recalled word for word when you refer back to them, and a periodic consistency check keeps the DM's notes in line with what happened. The prompt is built so Ollama reuses most of it between turns.
- **A DM with a plan**: a hidden notebook records the truth behind every thread and hint the DM introduces, what villains are doing off-screen, countdown clocks and the in-game time, so reveals match what was foreshadowed.
- **The hero's codex**: a player-facing encyclopedia of what your character knows or believes about people, places, creatures and lore. The DM keeps your character's perceptions honest to it, and NPCs only know what they witnessed.
- **Campaign generator**: describe a premise and the model designs an original setting, two to four interlocking plot threads with clues, NPCs with secrets, a bestiary and the DM's starting notebook in about 30 seconds.
- **5e rules built in**: a rules summary, all 15 conditions and a 23-creature bestiary from the SRD 5.1 go into the DM's prompt, so it runs monsters with real stat blocks.
- **Multiple campaigns**: each campaign has its own history, character sheet, setting, DM secrets, notebook, chronicle and pinned notes.
- **Sample campaign**: *Shadows over Briarhollow*, a solo starter adventure with a ready-to-play level 1 fighter.

## Requirements

- [Ollama](https://ollama.com) running locally (default `http://localhost:11434`)
- The model pulled: `ollama pull gemma4:31b`
- Python 3.11+ and Node.js 18+

## Offline and private

Everything runs on your computer, and once set up the app works with no internet connection:

- The model runs in Ollama on `localhost:11434`. The backend only listens on `127.0.0.1`, so other devices can't reach it.
- Campaigns are saved in `data\aidnd.sqlite3`. Rules, monsters and the sample campaign are bundled files, and fonts are bundled into the frontend build.
- The page makes no requests anywhere except the local backend.

Internet is only needed to set things up: `ollama pull`, and the first run of `run.ps1` (which installs Python and npm packages). Two settings can send your game elsewhere, and the Settings dialog warns about both: choosing an Ollama **cloud** model (names ending in `cloud`), or pointing the Ollama URL at another machine.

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

After each turn, the **bookkeeper** (part of the single background update described under the DM notebook) applies any item, gold or condition change the DM narrated but didn't tag. Its changes appear a few seconds after the reply, are deduplicated against the DM's own tags, and never touch HP, XP or stats. Turn it off in Settings if you prefer.

### Memory

Each DM request is built so it extends the previous one. That matters because Ollama only reuses its work on an unchanged prompt, and for gemma4 on Ollama's llama.cpp runner only when the change is within roughly the last 1,000 tokens; anything earlier means re-reading the whole prompt (4 to 7 seconds at 10 to 16k tokens). So:

1. **The system message** holds the fixed material (role and tag protocols, rules, setting, DM secrets, pinned notes, the chronicle, a one-line roster of every creature in the bestiary) followed by a **snapshot of the campaign state**: the DM notebook, full stat blocks for creatures in the scene, your character sheet and your codex.
2. **The conversation** follows word for word. When the state changes, a small `<dm-update>` with only the changes is attached to your newest message and stored with it, so it reads the same on every later turn. It also carries recalled moments and a one-line reminder of which creatures your character knows.
3. **The snapshot is rebuilt** only when that costs nothing extra or is overdue: when you edit the campaign, when the chronicle condenses history, or after about 2,500 tokens of updates.
4. **The background update after each turn** (notebook, NPC minds, codex and sheet fixes) is sent as a continuation of the DM's own conversation, so it reuses the DM's cached prompt instead of displacing it.

Measured on the sample campaign over ten real turns with gemma4:31b, the time Ollama spends reading the prompt fell from an average of 5.2 seconds per turn to about 1.1, and whole turns from 7 to 11 seconds to 3 to 6.

What goes into the snapshot is filtered to the scene. Full stat blocks are sent only for creatures named in the last few messages or in the notebook's plans (a creature that shows up later arrives in an update). Once the codex passes about 1,500 tokens, or the NPC minds about 600, only entries named in recent messages are sent in full; the rest are listed by name.

When recent messages fill about 60% of the room left in the context window, the oldest are summarized into the **chronicle**, leaving about 30% word for word. The chronicle tracks the story so far, quests and leads, and promises, debts and items; people, places and lore live in the codex and notebook. Each summary is a snapshot, so rewinding past one restores the previous chronicle.

**Recall**: when your message mentions something distinctive from long ago (a name, a place), the app searches the messages the DM can no longer see word for word and adds up to three verbatim excerpts to the reference block. The search ranks words by how rare they are in the campaign, with names counting double, so everyday words don't trigger it.

**Consistency check**: every ten DM turns, and after the chronicle condenses, a background call compares the notebook and codex against the chronicle and recent messages, then fixes contradictions such as a slain NPC still plotting off-screen, a finished thread still open, or a codex entry the story has already disproved. Your character's mistaken beliefs are deliberately left alone. The last report and a **Check now** button are on the Campaign tab behind the spoiler toggle, and fixes roll back with Rewind like everything else.

**Context meter**: the bar above the chat input shows how full the context window is. Hover it for the cost of each part (fixed instructions, snapshot, updates, conversation) and how much of the last reply's prompt Ollama reused.

### The DM notebook

The model has no memory between turns, so anything the DM improvises (a stranger watching you, a strange noise, a rumor) has no truth behind it until someone writes one down. After each DM turn, a short structured call (the "keeper") reads the exchange and records a small diff in the notebook:

- **Threads**: every open thread, its hidden truth, how it links to others, and its next beat
- **Foreshadowing**: the decided truth behind anything unexplained the hero noticed, and its intended payoff
- **Off-screen**: what villains and key NPCs are doing right now
- **NPC minds**: for each important NPC, their attitude toward the hero (friendly, indifferent or hostile) and what they know, believe and want. NPCs only learn what they witness or are told, and the DM checks this before voicing them, so an NPC who wasn't there can't react to it
- **Clocks**: countdowns to what happens if the hero does nothing, advanced as in-game time passes
- **Time**: the in-game day and time of day

The DM reads the notebook every turn and treats it as newer than the original secrets. The keeper is one background call per turn that also handles the codex and the bookkeeper's sheet fixes. It takes about 4 to 6 seconds while you read, the screen refreshes when it finishes, and your next turn waits for it if needed. Notebook versions roll back with Rewind and Regenerate like the chronicle. The sample campaign ships with a starting notebook; generated campaigns get one from the generator. Turn the notebook off in Settings if you prefer.

### The hero's codex

The **Codex** tab is your character's encyclopedia: People, Places, Creatures and Lore, each entry saying what your character knows or believes and how they learned it. The same keeper call keeps it updated. Beliefs can be wrong. If the villagers blame goblins, that's what the codex says, while the hidden notebook holds the truth.

The DM limits your character's perceptions to the codex. Something your character has never encountered is described from the outside, not named, unless someone introduces it or you succeed on a knowledge check (Arcana, Religion, Nature or History). Creature entries start as what you saw ("Shambling corpse") and fill in as you fight them or pass checks. The codex is editable and rolls back with Rewind and Regenerate; the sample campaign starts with what Rowan knows from the Border Watch and Bram's letter.

## Layout

```
backend/app/
  main.py         FastAPI routes; serves the built frontend
  engine.py       Turn loop: stream DM, roll its dice, chain until the player acts
  prompts.py      DM request: fixed prompt, state snapshot, per-message updates, relevance filtering, recall
  rolls.py        Roll-tag parsing and resolution against the character sheet
  state.py        Character sheet tags (damage, items, gold, conditions, XP, stats)
  bookkeeper.py   Filters and applies sheet changes the DM forgot to tag (found by the keeper call)
  memory.py       Chronicle: summarizes older messages into long-term memory
  consistency.py  Periodic check that fixes contradictions in the notebook and codex
  notebook.py     DM notebook (incl. NPC minds) and hero codex: format, and the post-turn keeper
  generator.py    Campaign generator: premise to setting, plot, notebook and opening
  dice.py         Dice expression parser (2d6+3, 2d20kh1, ...)
  character.py    5e character model and modifier math
  db.py           SQLite storage
  content/srd/    5e SRD 5.1 rules, conditions and monsters
  content/campaigns/briarhollow/   Sample campaign
frontend/src/     React + TypeScript UI
```

## Roadmap

- Embedding search to complement keyword recall and name-based filtering
- Combat tracker: initiative order and monster HP on screen
- A check on every reply that the DM hasn't spoken or acted for the player character
- Character creation wizard (races, classes, spells from the SRD)

## License notes

Rules text, conditions and creature stat blocks are condensed from the System Reference Document 5.1 by Wizards of the Coast LLC, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode). See [backend/app/content/srd/LICENSE-SRD.md](backend/app/content/srd/LICENSE-SRD.md). The sample campaign and its setting are original.
