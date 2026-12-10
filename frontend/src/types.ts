export type Ability =
  | "strength"
  | "dexterity"
  | "constitution"
  | "intelligence"
  | "wisdom"
  | "charisma";

export const ABILITIES: Ability[] = [
  "strength",
  "dexterity",
  "constitution",
  "intelligence",
  "wisdom",
  "charisma",
];

export const SKILLS: Record<string, Ability> = {
  acrobatics: "dexterity",
  "animal handling": "wisdom",
  arcana: "intelligence",
  athletics: "strength",
  deception: "charisma",
  history: "intelligence",
  insight: "wisdom",
  intimidation: "charisma",
  investigation: "intelligence",
  medicine: "wisdom",
  nature: "intelligence",
  perception: "wisdom",
  performance: "charisma",
  persuasion: "charisma",
  religion: "intelligence",
  "sleight of hand": "dexterity",
  stealth: "dexterity",
  survival: "wisdom",
};

export interface Attack {
  name: string;
  to_hit: number;
  damage: string;
  damage_type: string;
  notes: string;
}

export interface Character {
  name: string;
  race: string;
  class: string;
  level: number;
  subclass?: string;
  xp: number;
  background: string;
  alignment: string;
  abilities: Record<Ability, number>;
  max_hp: number;
  hp: number;
  temp_hp: number;
  ac: number;
  speed: number;
  hit_dice: string;
  skill_proficiencies: string[];
  skill_expertise: string[];
  save_proficiencies: string[];
  attacks: Attack[];
  features: string[];
  spells: string[];
  inventory: string[];
  gold: number;
  languages: string[];
  conditions: string[];
  backstory: string;
  spell_slots: SpellSlots[];
  pact_magic: boolean;
  resources: Resource[];
  concentration: string;
  hit_dice_spent: number;
  death_saves: { successes: number; failures: number };
  stable: boolean;
  dead: boolean;
  exhaustion: number;
  arcane_budget?: number;
  rules_init: boolean;
  armor?: string;
  shield?: boolean;
  pending_levelup?: PendingLevelUp[];
  /** Options taken from a guidebook in the player's library: kept with their source, the DM rules on them. */
  library_options?: LibraryOption[];
}

export type GuidebookKind = "race" | "subclass" | "spell" | "feat";

/** A guidebook option as kept on the character sheet. */
export interface LibraryOption {
  kind: GuidebookKind;
  name: string;
  class: string;
  level: number | null;
  book_id: number | null;
  book: string;
  source: string;
  page: number | null;
  dm_adjudicates: boolean;
}

/** A guidebook option as the options list returns it; `summary` is a short local excerpt (30 words at most). */
export interface GuidebookOption {
  id: number;
  kind: GuidebookKind;
  name: string;
  class: string;
  level: number | null;
  page: number;
  book_id: number;
  book: string;
  source: string;
  dm_adjudicates: boolean;
  summary: string;
}

export interface GuidebookSource {
  book_id: number;
  title: string;
  initials: string;
  counts: Record<GuidebookKind, number>;
}

export interface GuidebookOptions {
  /** false with no library, no guidebook options, or while lookup is off: then no filter row is shown */
  enabled: boolean;
  reason: string;
  sources: GuidebookSource[];
  options: GuidebookOption[];
}

/** A level gained by the DM's [[level up]] or [[xp]] tag whose choices the player hasn't made yet. */
export interface PendingLevelUp {
  level: number;
  hp_gain?: number;
  open: Record<string, number | string | boolean>;
}

/** One option of a level-up choice (the backend sends `value` back). */
export interface LevelUpOption {
  value: string;
  label: string;
  summary?: string;
  level?: number;
  /** a guidebook option: the book's initials, and the flag that the app doesn't apply its rules */
  source?: string;
  dm_adjudicates?: boolean;
}

export interface LevelUpSpec {
  label: string;
  required?: boolean;
  /** an optional choice a DM-granted level keeps open (the warlock's swaps) */
  defer_open?: boolean;
  /** a caveat shown above an optional choice (the cantrip swap is beyond SRD 5.1) */
  note?: string;
  count?: number;
  exact?: boolean;
  kind?: string;
  prepared_count?: number;
  spell_level?: number;
  options?: LevelUpOption[];
  drop?: LevelUpOption[];
  learn?: LevelUpOption[];
  points?: number;
  max_score?: number;
  abilities?: Record<string, { score: number; plus1: boolean; plus2: boolean }>;
  /** hit points: the die, CON modifier, the average gain and the roll expression */
  die?: number;
  con_mod?: number;
  bonus?: number;
  average?: number;
  gain_average?: number;
  roll?: string;
  /** pending levels: the average already applied */
  applied?: number | null;
  /** a choice only the SRD subclass has: hidden when a guidebook subclass is picked */
  srd_subclass?: boolean;
}

export interface LevelUpSlot { level: number; max: number; pact: boolean }
export interface LevelUpResource { name: string; max: number; recharge: string }

export interface LevelUpPlan {
  level: number;
  from_level: number;
  class: string;
  hp: LevelUpSpec;
  proficiency_bonus: { before: number; after: number };
  features: { added: string[]; replaced: { old: string; new: string }[]; removed: string[]; /** lines only the SRD subclass brings */ srd_subclass?: string[] };
  slots: { before: LevelUpSlot[]; after: LevelUpSlot[] };
  resources: { before: LevelUpResource[]; after: LevelUpResource[] };
  choices: Record<string, LevelUpSpec>;
}

export interface LevelUpPendingView {
  level: number;
  hp_gain?: number | null;
  open: Record<string, number | string | boolean>;
  choices: Record<string, LevelUpSpec>;
}

export interface LevelUpInfo {
  level: number;
  xp: number;
  xp_needed: number | null;
  xp_reached: boolean;
  plan: LevelUpPlan | null;
  pending: LevelUpPendingView[];
}

export interface SpellSlots {
  level: number;
  max: number;
  remaining: number;
}

export interface Resource {
  name: string;
  max: number;
  remaining: number;
  recharge: "short" | "long";
  pool: boolean;
}

export interface CampaignSummary {
  id: number;
  name: string;
  description: string;
  character_summary: string;
  message_count: number;
  updated_at: string;
}

export interface Campaign {
  id: number;
  /** Only on a PATCH response: what a hand-edited class or level changed on the sheet. */
  notes?: string[];
  name: string;
  description: string;
  setting: string;
  dm_notes: string;
  journal: string;
  opening: string;
  monsters: string[];
  character: Character;
  template_id: string | null;
  chronicle: string;
  chronicle_through: number;
  notebook: string;
  notebook_through: number;
  codex: string;
  codex_through: number;
  audit: string;
  audit_through: number;
  atlas: string;
  atlas_through: number;
  combat: CombatState | null;
  layout?: Layout;
  /** The library adventure in play (backend/app/campaign_library.py), or null. */
  adventure?: { book: string; title: string; chapter: number; chapter_title: string; finished_adventures: FinishedAdventure[] } | null;
}

export interface LibraryAdventure {
  path: string; title: string; pages: number; level_min: number | null; level_max: number | null;
  /** where the book's range comes from: "stated" by the book, "monsters" (estimated from its Challenge lines) or null (none) */
  level_src?: string | null;
  /** `matter` marks front or back matter (cover, credits, index...): not a chapter you can start at. */
  chapters: { chapter: number; title: string; start_page: number | null; end_page: number | null; level_min: number | null; level_max: number | null; level_src?: string | null; matter?: "front" | "back" | null }[];
  /** The first real chapter (the default start). */
  first_chapter: number | null;
}
/** An adventure the campaign finished or left (backend/app/adventure_chain.py). */
export interface FinishedAdventure { book: string; title: string; level: number; chapter: number; chapter_title: string; outcome: "finished" | "left" }
/** The chain keys of the Adventure block (titles and numbers only). */
export interface ChainStatus { finished_adventures?: FinishedAdventure[]; offer_open?: boolean; suspended?: string | null; world?: string | null; ended?: string | null }
/** One "What's next?" card. `hook` is the model's own one-liner; `disabled` is why a library card can't be chosen now. */
export interface NextCard {
  id: string; kind: "road" | "adventure" | "return"; title: string; chapter: number; chapter_title: string;
  levels: string | null; chapters: number; entry: number | null; jump: boolean; world: "same" | "jump"; world_title: string;
  side_quest: boolean; hook: string; disabled: string;
  /** The adventure states no level anywhere: offered last, tagged "level not stated". */
  level_unknown?: boolean;
  /** the levels are an estimate (the adventure states none) */
  levels_est?: boolean;
}
export type NextOffers =
  | { open: false; lookup_allowed: boolean; reason: string }
  | { open: true; id: string; why: "ended" | "left" | "request"; level: number; from: string; hooked: boolean; hook_error?: string; hint: string; cards: NextCard[]; lookup_allowed: boolean; reason: string };
export interface AdventureList { adventures: LibraryAdventure[]; lookup_allowed: boolean; reason: string }
/** A setting-book section the DM was given as lore for a place (book short title, section title, page; never text). */
export interface LoreUsed { book: string; title: string; page: number }
export type AdventureStatus =
  | ({ active: false; lore?: LoreUsed[] } & ChainStatus)
  | ({
      active: true; title: string; chapter: number; chapter_title: string; chapters: number; available: boolean;
      level_min: number | null; level_max: number | null; level_est?: boolean; note: string; lookup_allowed: boolean; reason: string;
      used: { chapter: number; title: string; page: number }[];
      lore?: LoreUsed[];
    } & ChainStatus);

export interface MapArea { id: string; name: string; x: number; y: number; w: number; h: number; note?: string }
export interface MapExit {
  id: string; name: string; kind: string; x: number; y: number; from: string; to: string | null; to_name?: string;
  state: "open" | "closed" | "locked";
}
export interface MapFeature { name: string; x: number; y: number; w: number; h: number; blocks?: boolean }
export interface MapToken {
  id: string; name: string; kind: "hero" | "monster" | "npc" | "object"; x: number; y: number; size?: number;
  combatant?: string; down?: boolean;
}
/** The scene's grid map (backend/app/maps.py). x grows east, y south, every square is 5 ft. */
export interface Layout {
  version?: number;
  name?: string;
  areas: MapArea[];
  exits: MapExit[];
  features: MapFeature[];
  tokens: MapToken[];
  hero?: string | null;
  distances?: Record<string, number>;
}

export interface Combatant {
  name: string;
  base: string;
  monster: string | null;
  hp: number;
  max_hp: number;
  ac: number;
  init: number;
}

export interface CombatState {
  active: boolean;
  combatants: Combatant[];
  hero_init: number | null;
}

export interface Template {
  /** the hero the story was written for (null for the blank campaign) */
  hero?: Character | null;
  id: string;
  name: string;
  description: string;
}

export interface RollRequest {
  kind: "check" | "save" | "attack" | "contest" | "roll";
  raw: string;
  target: string;
  dc: number | null;
  ac: number | null;
  mode: "normal" | "advantage" | "disadvantage";
  purpose?: string; // "concentration" for the app's own concentration save
  spell?: string;
  resolved?: number;
  button?: string;
}

export interface DiceRoll {
  expression: string;
  total: number;
  natural: number | null;
  breakdown: string;
  terms: { label: string; sign: number; rolls: number[]; kept: number[] }[];
}

export interface RollData {
  opponent?: string;
  opponent_total?: number;
  opponent_roll?: DiceRoll;
  by: "player" | "dm";
  kind: "check" | "save" | "attack" | "contest" | "roll" | "free" | "sheet";
  label: string;
  roll: DiceRoll;
  total: number;
  natural: number | null;
  dc?: number | null;
  ac?: number | null;
  success?: boolean;
  crit?: boolean;
  fumble?: boolean;
  mode?: string;
  note?: string;
  damage?: { roll: DiceRoll; total: number; type: string };
  summary: string;
}

export interface SheetActionBody {
  action: "short_rest" | "long_rest" | "spend_hit_die" | "use" | "restore" | "end_concentration" | "arcane_recovery" | "damage" | "heal";
  name?: string;
  amount?: number;
  level?: number;
  levels?: number[];
}

export interface SheetActionResult {
  ok: boolean;
  text: string;
  message: Message | null;
  character: Character;
}

export interface SheetChange {
  kind: string;
  text: string;
  ok: boolean;
  /** The DM repeated something the app had already done; the app ignored it. */
  duplicate?: boolean;
}

export interface Message {
  id: number;
  campaign_id: number;
  role: "player" | "dm" | "roll";
  content: string;
  data: {
    requests?: RollRequest[];
    changes?: SheetChange[];
    partial?: boolean;
    referee?: { kind?: "check" | "contest" | "attack"; skill?: string; dc?: number; reason: string; opponent?: string; weapon?: string };
    agency?: { revised: boolean; quotes: string[]; original?: string };
    combat_notes?: string[];
    map_notes?: { text: string; ok: boolean }[];
    combat_note?: string;
    /** On the player line that picks a "What's next?" card (kind "adventure_choice"). */
    card_kind?: "road" | "adventure" | "return";
  } & Partial<RollData>;
  created_at: string;
}

export interface Settings {
  ollama_url: string;
  model: string;
  temperature: number;
  num_ctx: number;
  think: boolean;
  bookkeeper: boolean;
  notebook: boolean;
  audit: boolean;
  auto_checks: boolean;
  agency_check: boolean;
  embed_model: string;
  library_path?: string;
}

export interface Status {
  ollama: boolean;
  models: string[];
  model_available: boolean;
  settings: Settings;
  embed_available?: boolean;
}

export interface ContextReport {
  num_ctx: number;
  used: number;
  parts: { label: string; tokens: number; kind: "stable" | "snapshot" | "turn" | "history" | "reserve" }[];
  older_messages: number;
  recalled: number;
  last_reply: {
    prompt_eval_count?: number;
    prompt_eval_cached_count?: number;
    prompt_eval_duration?: number;
    eval_count?: number;
    eval_duration?: number;
  } | null;
}

export type TurnEvent =
  | { type: "dm_start" }
  | { type: "token"; text: string }
  | { type: "message"; message: Message }
  | { type: "character"; character: Character }
  | { type: "combat"; combat: CombatState }
  | { type: "map"; map: Layout }
  | { type: "status"; text: string }
  | { type: "memory"; status: "working" | "done" | "error"; error?: string }
  | { type: "error"; error: string }
  | { type: "done" };

export type GenerateEvent =
  | { type: "progress"; stage: string; label: string; step: number; of: number }
  | { type: "campaign"; campaign: Campaign }
  | { type: "error"; error: string }
  | { type: "done" };

export interface SrdRace {
  id: string;
  name: string;
  race: string;
  bonuses: Record<string, number>;
  choose_bonuses?: number;
  speed: number;
  size: string;
  languages: string[];
  extra_languages?: number;
  skills?: string[];
  extra_skills?: number;
  traits: string[];
  ancestry?: boolean;
  bonus_cantrip?: { from: string; ability: string };
}

export interface SrdClass {
  id: string;
  name: string;
  hit_die: number;
  saves: string[];
  skill_count: number;
  skills: string[] | "any";
  features: string[];
  fighting_styles?: Record<string, string>;
  expertise?: number;
  spellcasting?: { ability: string; cantrips: number; known?: number; prepared?: boolean; spellbook?: number; slots: number; list: string; always?: string[] };
  primary: string[];
  /** the level at which the class picks its subclass (1 for cleric, sorcerer and warlock) */
  subclass_level?: number;
}

export interface SrdSpell {
  id: string;
  name: string;
  level: number;
  classes: string[];
  summary: string;
}

export interface CreationData {
  races: SrdRace[];
  classes: SrdClass[];
  spells: SrdSpell[];
  skills: Record<string, string>;
  abilities: string[];
  standard_array: number[];
  point_buy: { costs: Record<string, number>; budget: number };
  ancestries: Record<string, string>;
}

export type LibraryKind = "adventure" | "setting" | "guidebook" | "other";

export interface LibraryBook {
  path: string;
  title: string;
  kind: LibraryKind;
  status: "pending" | "indexing" | "indexed" | "unreadable";
  reason: string | null;
  pages: number;
  pages_done: number;
  ocr_pages: number;
  /** pages whose text layer was junk (a broken font encoding): read by OCR, else left blank */
  garbled_pages?: number;
  /** of those, pages still junk (blank, or kept as stored when OCR is missing) */
  garbled_left?: number;
  ocr: boolean;
  chapters: number;
  /** options found in a guidebook (races, subclasses, spells, feats) */
  options?: number;
  has_outline: boolean;
  level_min: number | null;
  level_max: number | null;
  /** "stated" by the book, "monsters" (estimated from its Challenge lines) or null (none) */
  level_src?: string | null;
  /** chapters that state their own level, and chapters given an estimated one (spread over the book's range) */
  chapters_stated?: number;
  chapters_estimated?: number;
  /** the chapters and levels come from a checked outline, not the app's own parse */
  checked_outline?: boolean;
}

export interface LibraryStatus {
  ocr_available: boolean;
  lookup: { allowed: boolean; reason: string };
  path: string;
  path_exists: boolean;
  folders: Record<string, number>;
  books: LibraryBook[];
  /** how many books use a checked outline */
  outlines?: number;
  total: number;
  done: number;
  indexed: number;
  unreadable: number;
  progress: { running: boolean; current: string | null; current_page: number; current_pages: number; error: string | null; phase: "scanning" | "reading" | null };
}