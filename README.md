# AI-DnD

A local web app where a local LLM runs as your **Dungeon Master** for D&D 5th Edition campaigns. It's in the spirit of SillyTavern, but built for one job: the model is always the DM, and the app handles the game mechanics.

- **Local models via Ollama**: the default model is `gemma4:31b`. Any installed Ollama model can be picked in Settings.
- **The app rolls the dice.** Before the DM answers, a referee decides whether your action needs an ability check (searching, sneaking, persuading...); if it does, you roll first and the DM narrates from the result. The DM also asks for checks, saves and attacks itself, and monster rolls are made by the app. The model never invents a roll.
- **Combat tracker**: enemies go on an on-screen tracker with initiative order, HP and AC. Your attacks on a tracked foe use its AC and apply the damage automatically.
- **Your choices stay yours**: every DM reply is checked for decisions made on your character's behalf ("you nod and follow him"), and rewritten if it crossed the line.
- **The world stays put**: a scene card shows where you are, what's around you and the exits, and every place you visit keeps its established layout. People and creatures are described when they first appear, and you can select any text in the story to **look closer**.
- **Character creation wizard**: build a level 1 hero from the SRD's 9 races and 12 classes, with standard array, point buy or rolled scores, skills, fighting styles, cantrips and spells, and the right HP, AC and attacks worked out for you.
- **The character sheet keeps itself up to date.** The DM tags damage, healing, items, gold, conditions, XP and level-ups as they happen, and a quick bookkeeping check after each turn catches item and gold changes the DM forgot to tag.
- **Long-term memory**: older play is condensed into a chronicle, old moments are recalled word for word when you refer back to them, and a periodic consistency check keeps the DM's notes in line with what happened. The prompt is built so Ollama reuses most of it between turns.
- **A DM with a plan**: a hidden notebook records the truth behind every thread and hint the DM introduces, what villains are doing off-screen, countdown clocks and the in-game time, so reveals match what was foreshadowed.
- **The hero's codex**: a player-facing encyclopedia of what your character knows or believes about people, places, creatures and lore. Names in the story that have an entry are underlined; click one to see it. The DM keeps your character's perceptions honest to it, and NPCs only know what they witnessed.
- **Campaign generator**: describe a premise and the model designs an original setting, two to four interlocking plot threads with clues, NPCs with secrets, a bestiary and the DM's starting notebook in about 30 seconds.
- **5e rules built in**: a rules summary, all 15 conditions and a 23-creature bestiary from the SRD 5.1 go into the DM's prompt, so it runs monsters with real stat blocks.
- **Multiple campaigns**: each campaign has its own history, character sheet, setting, DM secrets, notebook, chronicle and pinned notes.
- **Sample campaign**: *Shadows over Briarhollow*, a solo starter adventure with a ready-to-play level 1 fighter.

## Requirements

- [Ollama](https://ollama.com) running locally (default `http://localhost:11434`)
- The models: double-click **install-models.cmd**, or run `ollama pull gemma4:31b` (and optionally `ollama pull nomic-embed-text`)
- Python 3.11+ and Node.js 18+

## Offline and private

Everything runs on your computer, and once set up the app works with no internet connection:

- The model runs in Ollama on `localhost:11434`. The backend only listens on `127.0.0.1`, so other devices can't reach it.
- Campaigns are saved in `data\aidnd.sqlite3`. Rules, monsters and the sample campaign are bundled files, and fonts are bundled into the frontend build.
- The page makes no requests anywhere except the local backend.

Internet is only needed to set things up: downloading the models, and the first run of **start.cmd** (which installs Python and npm packages). Two settings can send your game elsewhere, and the Settings dialog warns about both: choosing an Ollama **cloud** model (names ending in `cloud`), or pointing the Ollama URL at another machine.

## Run it

Double-click a script in the project folder. No typing needed:

| Script | What it does |
| --- | --- |
| **start.cmd** | Starts the app and opens it in your browser. Close the window (or press Ctrl+C) to stop. If it's already running, it just opens the browser. |
| **stop.cmd** | Stops the app, whichever window it was started from. |
| **backup.cmd** | Saves a dated copy of all your campaigns to `data\backups\`. Safe while the app is running. |
| **install-models.cmd** | Downloads `gemma4:31b` and the optional `nomic-embed-text` into Ollama. |
| **test.cmd** | Runs the backend tests and checks the frontend builds. |
| **dev.cmd** | For editing the code: backend and frontend with live reload in two windows, opened at http://localhost:5173. |

**start.cmd** takes care of everything else. The first run creates the Python environment and builds the frontend. Later runs reinstall packages only when `requirements.txt` or `package.json` change, and rebuild the frontend only when its source is newer than the last build, so you never need a rebuild flag after pulling changes.

Under the hood it runs `run.ps1`, which also accepts `-Build` (force a rebuild), `-NoBrowser` and `-Port 8001`.

Campaign data is saved in `data\aidnd.sqlite3`. Set the `AIDND_DATA_DIR` environment variable to store it somewhere else. To restore a backup, stop the app and copy a file from `data\backups\` over `data\aidnd.sqlite3`.

## How it plays

- Type what your character does and press Enter. Text in parentheses or starting with `OOC` is treated as an out-of-character question.
- If your action needs a roll, a **Roll for it** card appears before any narration, with a **Roll** button showing your modifier. The DM can also call for rolls itself. The DC is hidden until you roll.
- Select any words in the story (a person, an object, a doorway) and click **🔍 Look closer** to have your character examine it. The DM describes only what you can see and doesn't move the story on.
- Click an underlined name to open its codex entry.
- The **📍 scene card** above the story shows where you are; open it for the surroundings, who's there, the exits, and every place you've been. During a fight, the **combat tracker** shows initiative order and everyone's HP.
- The **🗺 map strip** under the scene card and tracker draws the scene's layout at a glance (rooms with a 5-ft grid and A1-style labels, fixtures, exits drawn on the wall and labelled with where they lead, shown open, closed or locked). Your hero is a gold circle, foes red circles, neutral people blue-grey diamonds, down foes dimmed with an X, Large creatures cover their squares. It fits your room (a big map scrolls), is read-only (only the DM's `[[map]]` tags and you, never a dragged token, move anyone), and redraws after every DM turn, Rewind and Regenerate without a reload. For that one turn a dashed ghost marks where a creature stood before it moved, and a chip in the header says what changed. Click a token or an exit for its distance from you (for example "Goblin 2 - 15 ft, in longbow range · AC 15 · 7/7 HP", HP and AC from the combat tracker), **Hide** collapses it to a one-line summary (remembered), and "Who is where" lists everything as text. With no layout yet it says so.
- The app notices changes made outside it (a script using the API, another browser tab, a hand edit of the database) within a few seconds, and when you return to the tab: it polls `GET /api/campaigns/{id}/revision`, a change stamp that moves when the sheet, the scene record (map, atlas, combat, notebook) or the messages change, and refetches the campaign only then, so the Character tab, map, scene card and tracker follow. It waits while a DM turn or a sheet save is in flight, and an open sheet editor keeps what you have typed (Save writes only your changes over the latest sheet).
- **Character tab → New…** opens the character creation wizard. It replaces the current character when you finish (it asks first).
- Roll freely with the dice tray or `/roll 2d6+3`.
- Changes to your sheet appear as chips under the DM's message (for example "−5 HP slashing" or "Lost Bram's letter") and apply to the Character tab immediately. You can still edit the sheet by hand at any time.
- The Character tab shows **hit dice** in the HP box and a **Resources** block under it: spell slots as pips per level (pact slots are labelled), limited-use features as pips or a bar with −/+ for pools like Lay on Hands, and a **Concentrating** banner (✕ ends it). Click a pip to spend or restore one by hand (the pips wait while another sheet change is saving, so a click can't overwrite a fresh change with an old copy). Editing the level by hand sets the hit-dice count to the new level. **Short rest** and **Long rest** buttons ask first and list what will change; the short rest dialog is where you spend hit dice (one press per die, the roll is shown) and, for a wizard, pick slots for **Arcane Recovery**. A long rest needs at least 1 HP, and a short rest or Arcane Recovery is refused while the hero is dying (a stable hero may rest). At 0 HP the HP box turns red with a DYING, STABLE or DEAD tag and death-save dots (the roll itself stays on the DM message's button), and a strip above the chat shows concentration or the death-save tally while it matters. Rests and hit dice show as a small line in the chat. Exhaustion (0-6) sits beside Conditions, and **Edit** has the slot maxima, pact magic and feature rows.
- **Levelling up** is the app's job, not the DM's. When the DM awards a level (`[[level up]]`, or XP that crosses a threshold) the level is applied at once with the average hit die, the SRD subclass and nothing else, and the chip lists exactly what you gained (new and changed features with their one-line summaries, new slots and uses); anything that needs a choice (an ability score improvement, new spells and cantrips, a fighting style, invocations...) waits behind a **Finish level-up** prompt on the Character tab (the chat line points to it), which opens the same dialog on just the open choices and lets you roll the hit die instead of taking the average. You can also take the next level yourself with the **Level up** button under the XP line (always available below level 20; a note says how much XP is short, since milestone leveling is fine): a stepper dialog walks through only the steps this level has (Overview of what is new, Hit points as the average or an app roll, Subclass, class choices, Ability scores with +2 to one or +1 to two, Spells, Confirm), you make every choice, and nothing changes until you press Confirm and all of them are legal; closing the dialog after making picks asks before discarding them. Every derived number follows: proficiency bonus, spell save DC and attack, cantrip damage dice, weapon to-hit and damage, AC (armor and DEX, Unarmored Defense, Draconic Resilience), max HP (a higher CON modifier adds hit points for every earlier level) and the uses of features such as Bardic Inspiration. A warlock's level-up also offers two optional swaps (SRD 5.1): replace one Eldritch Invocation you know with another you could learn at that level (same pact, cantrip and level prerequisites as a new invocation, and not one you already know or are picking now) and replace one known warlock spell with another of a level you have pact slots for (SRD 5.1 lets a warlock swap spells, not cantrips). A third, clearly labelled "Optional rule (beyond SRD 5.1): your DM may not use it", lets the warlock replace one known warlock cantrip with another warlock cantrip not yet known (`cantrip_swap`; not one an invocation needs, such as Eldritch Blast for Agonizing Blast); the sheet's cantrip attack row follows the swap. All three are skippable ("Keep my invocations", "Keep my cantrips"), so a level-up whose only open choices are swaps finishes in one click; a DM-granted level keeps them open behind Finish level-up, where an untouched swap counts as kept (applying with nothing picked closes them as they are). Level-ups are recorded in the story, so the DM is told exactly what was gained and narrates it without inventing mechanics, and Rewind and Regenerate undo them. Sheets saved before the app recorded armor keep their AC and the app says so. Editing the class or level by hand on the sheet does the same clean-up: the old class's features, resources, slots and spells go, the new class's arrive, hit dice take the new die, HP stays as you set it, and the PATCH response lists what changed under `notes`.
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
| `[[contest Athletics/Acrobatics vs Guard Athletics +1]]` | Opposed roll: you roll your better listed skill, the app rolls the creature's; higher total wins |

If the model starts narrating the outcome after a tag, the app cuts it off so the DM can't decide a result before the dice do. A monster's attack and damage rolls take the dice of its stat block (a repeated damage roll for a creature without Multiattack is dropped), except a roll that is one of the action's riders, which keeps the rider's own dice (the Giant Spider's `[[roll 2d8 | Giant Spider bite poison]]` stays 2d8 next to the bite's 1d8+3; a rider is found by its dice or by the label naming its damage type, "extra damage" or "failed save"; a roll with the wrong dice that carries the bite's own modifier or says "damage" is the bite and is corrected to 1d8+3, and a rider aimed at another creature or naming a spell is left alone), and `[[damage N]]` for your hero is changed to the total that was rolled; if the DM skips the damage roll after a hit, the app rolls it from the stat block. When a monster's attack on your hero is a natural 20, its damage uses the stat-block dice doubled with the modifier added once (a 1d12+3 hit becomes 2d12+3), whether the DM wrote the damage roll or the app rolled it; each damage roll is matched to its own attack roll, so one crit in a multiattack doubles only that hit; a rider written into the hit ("plus 7 (2d6) fire damage") doubles with it, but a save-based rider such as the spider's poison does not, because it comes from the save, not the attack roll; if the DM splits a crit into its damage and a "crit damage" roll of the same dice, the second is not rolled (the doubled roll already holds it). Within a reply a monster's attack rolls are resolved before its damage rolls, so the roll lines can appear in that order rather than the order the DM wrote them. A hit that forces a save on its stat block (a ghoul's claws) always gets that save requested. A death save is only asked of a hero who is dying, never a dead, stable or conscious one.

**The referee**: the DM alone tended to resolve attempts in prose ("you trace the smell to the cellar") without asking for a roll. So before the DM sees your action, a short structured call decides, by the 5e rule of "uncertain outcome and failure matters", whether it needs a check, which skill, and the DC. It rules one of three kinds: an ability **check** against a DC, a **contest** against a specific creature (grabbing, shoving, tripping, sneaking past a watcher), or an **attack**, which puts the target on the combat tracker with its bestiary stats so the app knows its AC and HP. The app posts the request with a Roll button and the DM narrates only after you roll. Conversation, simple actions and out-of-character questions are left alone. The same call also reports what your hero spends or does, and the app applies it before the DM narrates: a spell you cast spends the slot (or is refused, and concentration switches), a limited-use feature you use is spent (or refused), a night's sleep or an hour's rest is applied as a long or short rest, and an attack gets advantage or disadvantage from the situation. The referee reports the two separately, from the target and the surroundings only, never from your own conditions: advantage if the target can't see you, is blinded, restrained, paralyzed, stunned or unconscious, or is prone within 5 feet; disadvantage if the target is prone farther away or you shoot with a hostile creature within 5 feet. Both can be true. When the scene has a map, the grid replaces the referee's guess for the two distance cases of a ranged attack (beyond normal range, a hostile creature within 5 feet; see "Distances come from the grid" under Map tags) and the referee also reports where your hero moves this turn (`move_to`: a creature, exit or feature on the map, or squares as `x,y`; and whether you Dash), which the app applies along the grid before the DM narrates. If the referee misses plain wording ("I walk to the bar counter"), the app catches it too, and only when the place is on the map. The app then combines them with your own conditions: any advantage plus any disadvantage is a normal roll, and they never stack (a blinded hero attacking a blinded goblin rolls normally). A sheet line in the chat shows what happened, the DM is told ("the app cast Bless" or "the app refused: no slots left; narrate it failing"), and if the DM writes the same `[[cast]]`, `[[use]]` or `[[rest]]` tag the app ignores the duplicate. Healing from your own spells and features is rolled by the app too: Cure Wounds is 1d8 + your spellcasting modifier (one more d8 per slot level above 1st), Healing Word 1d4 + modifier (one more d4 per level), Second Wind 1d10 + fighter level, Lay on Hands the points spent. A refused cast or use heals nothing, and the DM's own `[[cast]]` and `[[use]]` tags are refused while the hero can't act (paralyzed, stunned, incapacitated, petrified, unconscious or at 0 HP), and a DM `[[heal]]` that repeats the app's heal is ignored. The app also owns the level-up features of an attack: the Attack action posts one attack request per attack Extra Attack gives (two at level 5 for a fighter, barbarian, monk, paladin or ranger; a fighter gets three at 11 and four at 20) unless the referee reports a single attack (an opportunity attack), and the DM narrates only after the last of them is rolled (if a hit drops the foe, the rest aimed at it are dropped); a declared **Reckless Attack** (barbarian level 2) gives the Strength melee attacks advantage (matched to the sheet attack the app will roll, so not a bow or a Dexterity finesse weapon), which cancels against any disadvantage, and tells the DM that attacks against the hero have advantage until the hero's next turn; a monk's **Flurry of Blows** spends 1 ki (refused with none, or with no attack) and adds two unarmed strikes after the attack, and **Patient Defense** and **Step of the Wind** spend 1 ki. A monk's **Martial Arts** bonus strike is the app's too: when the Attack action is made with an unarmed strike or a monk weapon (a shortsword or a simple melee weapon that isn't two-handed or heavy) and the referee reports a bonus-action unarmed strike (or a monk's words say "and a bonus unarmed strike" or "punch with my off hand"; out-of-character text and other classes' two-weapon wording such as "strike with my off-hand dagger" never count), the app posts one more unarmed strike request after the attack(s), no ki, and brings the sheet's Unarmed strike row to the Martial Arts die of the monk's level (d4, d6 at 5, d8 at 11, d10 at 17; the higher of Strength or Dexterity for to-hit and damage). Flurry of Blows uses the same bonus action and replaces it, and it is refused with a sheet line for a non-monk, a monk in armor or with a shield, and an attack with a weapon that isn't a monk weapon. `[[xp N]]` is always the amount gained and levels the hero up by itself, so a `[[level up]]` in the same reply as a levelling `[[xp]]` is ignored (it was giving a second level and a total of 6,500 XP), and in the other order the award counts from the XP the hero had. It takes about a second and reuses the DM's cached prompt; turn it off with **Ask for rolls** in Settings.

### Combat tracker

| Tag | Effect |
| --- | --- |
| `[[spawn goblin x3]]`, `[[spawn bandit as Varga]]`, `[[spawn Cult Leader hp 30 ac 14]]` | Adds enemies (numbered Goblin 1, 2, 3) with HP and AC from the bestiary, and rolls their initiative |
| `[[attack Longsword vs Goblin 2]]` | Your attack: uses that foe's AC and applies the damage on a hit |
| `[[hurt Goblin 2 5]]`, `[[remove Goblin 3]]`, `[[end combat]]` | Damage from other sources, a foe that flees, the end of the fight |

Your Initiative check sets your place in the order. The DM sees the tracker (order, HP, AC) every turn. If the DM repeats one of your hits as a `[[hurt]]` tag, the app ignores the duplicate. The tracker rolls back with Rewind.

`[[spawn goblin x2 at 6,3]]` may say where on the map they appear (see Map tags); otherwise the app puts them on free squares about 30 ft from your hero.

### Map tags

The DM draws and updates the layout with `[[map ...]]` tags. The app validates every tag against the current layout (`maps.validate`); a bad one is refused, nothing changes, the DM is told why next turn, and the chip under its message says so. Layout tags apply first, then placements, then moves in the order written. Rewind and Regenerate roll all of it back.

| Tag | Effect |
| --- | --- |
| `[[map new The cellar]]` | A new place: replaces the layout (the app puts your hero and the creatures on the tracker on it; the hero stands beside the exit that leads back to where they came from, else on the first free square) |
| `[[map area Kitchen 12,0 6x8]]` | An area: name, top-left `x,y`, width x height in squares |
| `[[map door Kitchen door 11,4 to Kitchen closed]]`, `[[map exit Front door 5,7 to the village square]]` | An exit on an area's edge (door, opening, archway, stairs, window, passage, gate, hatch; `exit` means door). `to` is an area on the map (the square across the edge must belong to it) or a place off it; optional `from <area>`; open, closed or locked (doors and gates default to closed) |
| `[[map feature Bar counter 8,1 3x1]]` | A fixture that blocks movement (`walkable` for a rug) |
| `[[map open Kitchen door]]`, `close`, `lock`, `unlock` | An exit's state |
| `[[map place Goblin 2 at 6,3]]` | Puts a creature on the map: one on the tracker, or an NPC in the scene's present list. A taken or invalid square falls back to the nearest free one. Your hero is never placed by a tag |
| `[[map move Goblin 2 to 4,3]]`, `[[map move Goblin 2 to Rowan]]` (an arrow works for "to": `Goblin 2 -> Rowan`, `Goblin 2 → Rowan`) | Walks it along the shortest path (diagonals count 5 ft; a Large creature needs its whole footprint clear) at most its walking speed (stat block, default 30 ft); a longer move stops where the speed runs out and the DM is told where; no path (a closed door in the way) is refused. A reply's moves share the creature's speed. **The DM can never move your hero**: that tag is refused, and your hero moves only when you say so |
| `[[map remove Bar counter]]` | Takes a feature, an exit or a free token off the map |

**Distances come from the grid** (`distances.py`, `maptags.py`). With a map that has the relevant tokens, the app, not the model, decides movement, reach and range; with no map nothing changes. Distance is 5 ft a square, diagonals included, between the nearest squares of the two creatures.

- **Your movement.** The app moves your hero token along the shortest path, at most your sheet speed (doubled by Dash; 0 while grappled, restrained or similar) less what it already moved this turn, before the DM narrates. Known simplification: "this turn" is since your latest message (the combat tracker keeps no round or turn counter), so two messages in one round each get a full speed. Out of combat there is no distance limit. A chip and a note tell the DM what happened ("Rowan moved 25 ft to 4,3"); a move that runs out of speed stops there and says so; a blocked one (a closed door) is refused with the reason. The model never moves a token itself.
- **Melee reach.** Your attack on a foe beyond reach (5 ft; 10 ft with the reach property, from the sheet's notes or a glaive, halberd, pike, whip or lance) first moves you to the first square within your reach (a 10-ft glaive at 15 ft moves you 5 ft, not next to it) if the speed left this turn allows (a chip and a note), else the attack is refused before any dice and you and the DM are told the distance. An attack on a foe that is already down (0 HP in the tracker, or marked down on the map) is refused before any dice, and you and the DM are told ("Goblin 2 is already down"). A monster's melee attack roll on your hero works the same: out of its stat-block reach, the app walks it up to that reach within its walking speed if it has not used it this reply (a `[[map move]]` in the same reply counts), else the roll (and its damage roll) is not made and the DM is told why.
- **Ranged attacks.** From the weapon's, spell's or stat-block action's range, normal/long: beyond normal range is disadvantage, beyond long range is refused (a spell has one range: beyond it is refused). A conscious hostile creature within 5 ft of the attacker, the target included, is disadvantage too. A thrown weapon is a melee attack within reach and a throw beyond it. The grid adds these two cases of disadvantage (and is their only source); the referee's own advantage and disadvantage (a prone foe farther than 5 ft, say) still count and advantage and disadvantage still cancel. For a monster's ranged roll the app rolls `2d20kl1`. The roll's line shows the distance the app used.
- **The DM's map section** states the distances from your hero and says the app enforces these rules, so the narration matches.

Creatures on the tracker are on the map: a foe at 0 HP stays as a token marked down; a foe removed from the tracker, and every creature when `[[end combat]]` runs, leaves the map. The post-turn keeper never writes the layout. If the keeper reports a new location that doesn't match the map's place and the DM drew nothing new, the old map stays and the DM is told once that the new place has no map yet. In the DM's per-turn update only the changed map lines are sent (a moved token with its new distance from your hero, an added or removed thing, an exit's new state); the full map stays in the cached snapshot.

### Protecting your choices, and the dice

After each reply, a short structured call checks two rules. First, it quotes any sentence where the DM made your character do, say, think, feel or decide something you didn't declare. Second, it finds results the DM decided without dice for something done *to* your character, like a guard shoving you back or a goblin's blade landing: the reply is cut back to the moment the creature acts and ends with the roll it needed (its attack roll, a contest or your save), and any sheet change from the cut outcome is undone. Describing what you perceive, restating your own action, and involuntary results (taking damage, being knocked prone) are allowed. If something crossed the line, a second call rewrites just those parts, and the rewrite is only accepted if it keeps every tag exactly, since the app has already acted on them. A note under the message says what was removed. Turn it off with **Protect your choices** in Settings.

### Character sheet tags

The DM writes these inline. They don't pause the story:

| Tag | Effect |
| --- | --- |
| `[[damage 7 slashing]]`, `[[heal 5]]`, `[[temp hp 5]]` | HP (temp HP absorbs damage first; 0 HP adds Unconscious) |
| `[[item add Arrows x20]]`, `[[item remove Bram's letter]]` | Inventory, with quantities like `Torches (10)` |
| `[[gold +25]]`, `[[gold -5 sp]]` | Money |
| `[[condition add Poisoned]]`, `[[condition remove Poisoned]]` | Conditions. Exhaustion is a 0-6 counter: `[[condition add Exhaustion 3]]` sets it to exactly 3 (clamped to 0-6), `[[condition add Exhaustion]]` adds 1, `[[condition remove Exhaustion]]` lowers it by 1, `[[condition remove Exhaustion 2]]` lowers it by 2 (never below 0) |
| `[[xp 50]]`, `[[level up]]` | XP, and automatic level-ups at the 5e thresholds: the level, average hit die + CON, the class's new features, slots and uses are applied at once; choices (ASI, spells, class options) are left for the player to make on the Character tab |
| `[[set strength 17]]`, `[[set ac +1]]`, `[[set max hp 20]]` | Lasting stat changes |
| `[[cast Bless]]`, `[[cast Cure Wounds at 2nd level]]`, `[[cast Detect Magic ritual]]` | Spends a spell slot (cantrips and rituals are free; a warlock's Mystic Arcanum spell spends its once-per-long-rest use instead, never a pact slot, and can't be upcast; the Character tab shows it as a limited-use feature and a long rest, not a short one, restores it) and tracks concentration; a new concentration spell ends the old one. A spell that isn't on the sheet, or with no slot left, is refused: nothing is spent and the DM is told next turn |
| `[[use Second Wind]]`, `[[use Lay on Hands 5]]` | Spends a limited-use feature (Rage, Channel Divinity, Ki, Bardic Inspiration...) or points from a pool; refused when none are left |
| `[[concentration end]]` | Drops concentration |
| `[[rest short]]`, `[[rest long]]` | Restores features, slots, HP and hit dice per 5e (SRD 5.1): short rests refill short-rest features and warlock slots; long rests refill everything, restore all HP and half your hit dice, and need at least 1 HP |

Spell slots, limited-use features, hit dice and concentration live on the sheet and are shown to the DM. Damage follows 5e: 0 HP means unconscious and dying, damage at 0 HP is a failed death save (two on a critical hit), and massive damage kills outright. **The app runs death saves and concentration saves, not the DM.** When a DM turn ends with your hero at 0 HP, a **Death saving throw** button appears (10+ succeeds, a natural 1 counts as two failures, a natural 20 brings the hero back with 1 HP; three successes make them stable, three failures kill). Damage to a concentrating hero adds a **Concentration save** button (Constitution, DC 10 or half the damage, whichever is higher); failing it ends the spell. Both roll back with Rewind and Regenerate. The hero's conditions change their rolls automatically (Poisoned, Prone, Restrained and so on give disadvantage, Invisible gives advantage; Paralyzed and similar conditions fail Strength and Dexterity saves), and advantage and disadvantage cancel instead of stacking.

The sheet also has actions the UI can call (`POST /api/campaigns/{id}/sheet-action` with `short_rest`, `long_rest`, `spend_hit_die`, `use`, `restore`, `end_concentration` or `arcane_recovery` with `levels`: the slot levels to recover, up to half the wizard level rounded up, none 6th or higher, once per long rest; a `short_rest` can carry the same `levels`). They are recorded in the story so the DM sees them. Level-ups work the same way: `GET /api/campaigns/{id}/level-up` returns the next level's plan (`plan`: HP, proficiency bonus, features added, changed or removed, slots and resources before and after, and `choices` with the legal options for each), the levels the DM granted whose choices are still open (`pending`) and XP progress; `POST /api/campaigns/{id}/level-up` with `{"choices": {...}}` takes the next level (every choice is validated first, a refusal returns `ok: false` with the reason and changes nothing), and `POST /api/campaigns/{id}/level-up/resolve` settles open choices of a DM-granted level (`choices.level` picks which). Both record a chat line with `state_before`, so Rewind and Regenerate undo them; the choice shapes are in the `levelup.py` docstring. Older campaigns get slots and class features filled in from their class and level the first time they load.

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

**Embedding search**: with an embedding model installed (`ollama pull nomic-embed-text`, about 270 MB; the model is set in Settings), every message and codex entry is embedded in the background, and recall also finds moments that match by meaning ("the plant seller" finds "the herbalist's cottage"). Once the codex is large, entries close in meaning to your action are sent to the DM in full too. Without the model, recall uses keywords only.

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

### Scenes and places

The same keeper call records where your character is (location, a short description of its architecture, light and smells, who's present, the exits) and merges every physical fact the DM establishes about a place into that place's entry. The DM sees the current scene and the relevant places every turn and is told never to change a recorded layout. The scene card above the story shows it; the full record is editable on the Campaign tab as **Scene and places**.

The scene record also holds a **layout**: a simple grid map of the current place in 5-ft squares (at most 40x40; x east, y south). It lists areas (rooms as rectangles), exits (doors, openings, stairs, windows between areas or off the map, each open, closed or locked), fixtures that block movement, and a token for every hero and monster with its square and size (1 for Small or Medium, 2 Large, 3 Huge, 4 Gargantuan). The app owns it: the model never moves anyone. It is validated (inside the grid, areas don't overlap, exits on an area's edge, tokens inside areas, off blocking features and never sharing a square) and refused with reasons if not. Distances use the SRD 5.1 grid rule (every square, diagonals included, is 5 ft, measured between the nearest squares of larger creatures); walking paths can't cross walls, blocking fixtures or closed and locked exits, and a larger creature needs its whole footprint clear at every step (a Large creature can't fit through a 1-square door and can't squeeze). The layout is stored as a version beside the scene, so Rewind and Regenerate roll it back; campaigns with none load an empty one. When a layout exists, the DM sees it in the campaign state with the hero's distance to every token. `GET /api/campaigns/{id}/map` returns it (plus the hero's distances) and `PUT` replaces it by hand; the campaign payload carries it as `layout`. The DM changes it with `[[map]]` tags (see Map tags); the Map panel draws it (see How it plays).

### The hero's codex

The **Codex** tab is your character's encyclopedia: People, Places, Creatures and Lore, each entry saying what your character knows or believes and how they learned it. The same keeper call keeps it updated. Beliefs can be wrong. If the villagers blame goblins, that's what the codex says, while the hidden notebook holds the truth.

The DM limits your character's perceptions to the codex. Something your character has never encountered is described from the outside, not named, unless someone introduces it or you succeed on a knowledge check (Arcana, Religion, Nature or History). Creature entries start as what you saw ("Shambling corpse") and fill in as you fight them or pass checks. The codex is editable and rolls back with Rewind and Regenerate; the sample campaign starts with what Rowan knows from the Border Watch and Bram's letter.

## Your D&D library

The app can use your own D&D books as a local library: published adventures, setting books and rulebooks you already own. It is optional, and the app works fully without it.

- **Setting.** In Settings, "D&D library", paste the full path of a folder (no path is built into the app). Inside it the app reads three subfolders: `campaigns/` (adventures), `settings/` (setting books) and `guidebooks/` (rulebooks and option books).
- **Indexing.** "Index library" reads the PDFs in the background and keeps going if you close the dialog. For each book it stores the text of every page (searchable), the chapters (from the PDF's bookmarks, or from "Chapter ..." headings when it has none), and, for adventures, the level range of the book and of each chapter when the text says it (for example "for characters of 1st to 4th level"; unknown stays blank). It happens once: the next run skips books whose size and date haven't changed, and a run that was stopped or crashed resumes where it left off, losing at most the last 20 pages. "Re-index" redoes one book or all of them.
- **Books it can't read** are listed with the reason and skipped, never a failure: a scan OCR found no text in (or any scan, when OCR isn't installed), a zip or other non-PDF (listed the moment the folder is scanned), a book file sitting in the library root or a folder other than the three ("not in the campaigns, settings or guidebooks folder"), (including a "PDF" that is really a saved web page), an encrypted PDF, or a damaged one.
- **What counts as a book.** PDFs only. Hidden, system and temporary files (`Thumbs.db`, `desktop.ini`, `.DS_Store`, `~$` lock files, partial downloads) and other non-book files are ignored; archives and e-books (`.zip`, `.rar`, `.7z`, `.cbz`, `.epub`) are listed as "couldn't read" with a reason. A file that can't be opened (too-long path, permissions, a broken link) is reported the same way, and links leading outside the folder are skipped. Changing or clearing the folder drops the old folder's index (the file is removed or compacted, so no text stays behind).
- **OCR for scanned books.** Pages with no text layer are read by local OCR when the optional `rapidocr-onnxruntime` package is installed (it is in `requirements.txt`): each such page is rendered by `pypdfium2` and read by RapidOCR's bundled ONNX models, entirely offline. Only a book that is mostly scanned is OCR'd (at least half its pages have no text layer; a normal text book keeps its map and art pages blank, so indexing doesn't spend hours on pictures), and only its pages without a text layer, in the same 20-page batches (a stop or crash resumes without redoing finished pages; a stop also lands between OCR'd pages), and the book shows "indexed (OCR)" in Settings. A scan OCR can't read is "Scanned, OCR found no text." If the OCR engine is missing or breaks, the reason says OCR failed (the engine is built once, not retried per page); OCR lines scored under 0.5 are dropped. Without the package, scanned books are reported as unreadable as before. OCR is slow (about a second or more a page), so a scanned book can take a while; "Pause" keeps what it has read. Licences: `rapidocr-onnxruntime` Apache-2.0 (its PaddleOCR-derived models are Apache-2.0), `onnxruntime` MIT, `opencv-python` Apache-2.0 (MIT wrapper), `Shapely` BSD-3-Clause, `pyclipper` MIT, `Pillow` MIT-CMU, `numpy` BSD-3-Clause, `PyYAML`, `six` MIT, `protobuf` BSD-3-Clause, `flatbuffers` Apache-2.0.
- **Looking things up.** `backend/app/library_lookup.py` gives the DM the passages for the current chapter, area and NPCs, never the whole book: `find_passages(book, terms, chapter=...)` returns at most 6 passages of at most 300 words (default about 220, one per page, around the first match), under a token budget (1800 estimated tokens), ranked with FTS5 bm25 over the current chapter first and then the rest of the book; terms are an area key (`M3`) or name ("the old mill"), NPC names or a rule term. `chapter_outline` gives titles and page ranges without text, `level_info` the level range per adventure and chapter, and `find_setting_place` looks a place name up in the setting books. None of it is exposed through the API (which still never carries book text). **Off-machine guard:** `library_allowed(settings)` is false while the Ollama URL is not a loopback address (`localhost`, `127.x.x.x`, `::1`), so library text is never sent to a model on another machine; Settings shows why in the Library section.
- **Where it lives.** The index is `library.sqlite3` in the data folder next to `aidnd.sqlite3` (gitignored, and `AIDND_DATA_DIR` moves it). The books themselves are only ever read, never changed or copied. The API (`GET /api/library`, `PUT /api/library`, `POST /api/library/index`) reports counts, kinds, level ranges and reasons, never book text.
- **Privacy.** These books are commercial and copyrighted, so the library stays on your machine: nothing from it is committed, pushed, uploaded or put in the tests (the tests write their own tiny sample books). Text is extracted locally with `pypdfium2` (Apache-2.0/BSD). Stopping the backend lets a running index pass finish its page batch first, so it is never cut off inside the PDF reader.
## Layout

```
backend/app/
  main.py         FastAPI routes; serves the built frontend
  engine.py       Turn loop: stream DM, roll its dice, chain until the player acts
  prompts.py      DM request: fixed prompt, state snapshot, per-message updates, relevance filtering, recall
  rolls.py        Roll-tag parsing and resolution against the character sheet
  levelup.py      Level-up engine: plan, validated apply, resolve of open choices, derived-value refresh (AC, attacks, DC, HP)
  progression.py  SRD class progression data (features by level, subclasses, ASI levels, spell tables, choice lists)
  state.py        Character sheet tags (damage, items, gold, conditions, XP, stats, spells, features, rests)
  rules.py        SRD 5.1 tables and rules: spell slots, class features, rests, death saves, condition effects on rolls
  bookkeeper.py   Filters and applies sheet changes the DM forgot to tag (found by the keeper call)
  memory.py       Chronicle: summarizes older messages into long-term memory
  consistency.py  Periodic check that fixes contradictions in the notebook and codex
  notebook.py     DM notebook (incl. NPC minds) and hero codex: format, and the post-turn keeper
  library.py      The local D&D library: indexes your PDFs (text layer or local OCR) into library.sqlite3
  library_lookup.py  Chapter-scoped passage lookup for the DM and the off-machine guard
  scene.py        Current scene and the established facts of every location
  maps.py         Scene layout: grid areas, exits and tokens; validation, distances, walking paths, DM text
  maptags.py      The DM's [[map ...]] tags: validate, apply, place tracked creatures, moves by speed
  distances.py    Reach and range from the grid: melee reach, ranged bands, adjacent-hostile disadvantage, hero speed
  referee.py      Decides before the DM narrates whether an action needs a check, and what spell, feature or rest the hero declared
  declared.py     Applies that declared spell, feature or rest to the sheet, with app-rolled healing
  dicefix.py      Keeps the DM's monster dice and damage numbers on the stat block and the rolled totals
  agency.py       Checks each reply for decisions made for the player, and rewrites it
  combat.py       Combat tracker: spawn, initiative, HP, damage from the hero's attacks
  embed.py        Embedding search for recall (optional embedding model)
  builder.py      Character creation: SRD races, classes and spells to a level 1 sheet
  generator.py    Campaign generator: premise to setting, plot, notebook and opening
  dice.py         Dice expression parser (2d6+3, 2d20kh1, ...)
  character.py    5e character model and modifier math
  db.py           SQLite storage
  content/srd/    5e SRD 5.1 rules, conditions, monsters, races, classes, spells, equipment
  content/campaigns/briarhollow/   Sample campaign
frontend/src/     React + TypeScript UI
```

## Roadmap

- Level-up choices in the wizard (subclasses, new spells, ability score improvements)

## License notes

Rules text, conditions, creature stat blocks, races, classes, spells and equipment are condensed from the System Reference Document 5.1 by Wizards of the Coast LLC, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/legalcode). See [backend/app/content/srd/LICENSE-SRD.md](backend/app/content/srd/LICENSE-SRD.md). The sample campaign and its setting are original.
