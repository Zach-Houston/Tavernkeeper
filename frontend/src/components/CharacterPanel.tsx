import { useEffect, useMemo, useState } from "react";
import { CharacterWizard } from "./CharacterWizard";
import { LevelUpDialog } from "./LevelUpDialog";
import { DmBadge, SourceTag } from "./GuidebookOptions";
import { ABILITIES, SKILLS, type Ability, type Attack, type Character, type Resource, type SheetActionResult, type SpellSlots } from "../types";
import {
  DeathSaves, HitDiceRow, LongRestDialog, ResourcesBlock, ShortRestDialog, StateTag, Stepper, slotsOf, resourcesOf,
  type SheetRunner,
} from "./Resources";

const CONDITIONS = [
  "Blinded", "Charmed", "Deafened", "Frightened", "Grappled", "Incapacitated",
  "Invisible", "Paralyzed", "Petrified", "Poisoned", "Prone", "Restrained", "Stunned", "Unconscious",
];

// XP needed to reach levels 2..20.
const XP_THRESHOLDS = [
  300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000, 85000,
  100000, 120000, 140000, 165000, 195000, 225000, 265000, 305000, 355000,
];

const mod = (score: number) => Math.floor((score - 10) / 2);
const fmt = (n: number) => (n >= 0 ? `+${n}` : `${n}`);
const prof = (level: number) => 2 + Math.floor((Math.max(1, level) - 1) / 4);

function skillMod(c: Character, skill: string) {
  const base = mod(c.abilities[SKILLS[skill]] ?? 10);
  if (c.skill_expertise.includes(skill)) return base + 2 * prof(c.level);
  if (c.skill_proficiencies.includes(skill)) return base + prof(c.level);
  return base;
}

function saveMod(c: Character, a: Ability) {
  return mod(c.abilities[a] ?? 10) + (c.save_proficiencies.includes(a) ? prof(c.level) : 0);
}

const OPEN_LABELS: Record<string, string> = {
  hp: "hit points (roll instead of the average)", asi: "ability scores", subclass: "subclass", cantrips: "cantrips", spells: "spells",
  swap: "spell swap", magical_secrets: "Magical Secrets", mystic_arcanum: "Mystic Arcanum", fighting_style: "fighting style",
  expertise: "expertise", bonus_skills: "bonus skills", invocations: "invocations", pact_boon: "pact boon", metamagic: "metamagic",
  favored_enemy: "favored enemy", natural_explorer: "favored terrain", circle_terrain: "circle terrain", dragon_ancestor: "dragon ancestor",
  hunters_prey: "Hunter's Prey", defensive_tactics: "defensive tactics", hunter_multiattack: "Multiattack",
  superior_hunters_defense: "Superior Hunter's Defense",
};

interface Props {
  campaignId?: number;
  /** Takes the next level (`apply`) or settles a DM-granted level's open choices (`resolve`). */
  onLevelUp?: (mode: "apply" | "resolve", choices: Record<string, unknown>) => Promise<SheetActionResult>;
  character: Character;
  /** `base` is the character the edit was made from, so only what it changed is written over the latest sheet. */
  onSave: (c: Character, base?: Character) => Promise<void>;
  onSheetAction: SheetRunner;
  /** A sheet write is in flight somewhere: quick edits wait so they can't build on an old copy. */
  locked?: boolean;
  /** A DM turn is running: the level-up dialog's Confirm waits for it. */
  turnBusy?: boolean;
  /** What the last sheet save changed beyond the edit itself (features, spells or resources dropped or added). */
  notes?: string[];
  onDismissNotes?: () => void;
}

export function CharacterPanel({ campaignId, onLevelUp, character, onSave, onSheetAction, locked = false, turnBusy = false, notes = [], onDismissNotes }: Props) {
  const [levelUp, setLevelUp] = useState<"apply" | "resolve" | null>(null);
  const [editing, setEditing] = useState(false);
  const [rest, setRest] = useState<"short" | "long" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [amount, setAmount] = useState("");
  const c = character;

  const adjustHp = (sign: 1 | -1) => {
    const n = parseInt(amount, 10);
    if (!n || n < 0 || wait) return;
    setAmount("");
    // The backend applies the same rules as the DM's damage and heal tags (death saves, massive damage).
    run({ action: sign < 0 ? "damage" : "heal", amount: n }).catch(() => undefined);
  };

  /** Sheet actions that fail (the DM is mid-reply, say) show a line instead of closing silently. */
  const run: SheetRunner = async (body) => {
    setError(null);
    try {
      const out = await onSheetAction(body);
      if (!out.ok) setError(out.text);
      return out;
    } catch (e) {
      setError(String((e as Error).message));
      throw e;
    }
  };
  // One save at a time: a second click while one is in flight would build on a stale sheet.
  const [saving, setSaving] = useState(false);
  const wait = saving || locked;
  const save = (next: Character) => {
    if (wait) return;
    setError(null);
    setSaving(true);
    onSave(next, c)
      .catch((e) => setError(String((e as Error).message)))
      .finally(() => setSaving(false));
  };

  const toggleCondition = (name: string) => {
    const has = c.conditions.includes(name);
    save({ ...c, conditions: has ? c.conditions.filter((x) => x !== name) : [...c.conditions, name] });
  };

  if (editing) {
    return (
      <CharacterEditor
        character={c}
        onCancel={() => setEditing(false)}
        onSave={async (next, base) => {
          await onSave(next, base);
          setEditing(false);
        }}
      />
    );
  }

  const hpPct = Math.max(0, Math.min(100, (c.hp / Math.max(1, c.max_hp)) * 100));
  const xpNeeded = c.level < 20 ? XP_THRESHOLDS[c.level - 1] : null;
  const xpReady = xpNeeded !== null && (c.xp ?? 0) >= xpNeeded;
  const xpPct = xpNeeded ? Math.min(100, ((c.xp ?? 0) / xpNeeded) * 100) : 100;
  const openLevel = (c.pending_levelup ?? [])[0];
  const canLevel = !!campaignId && !!onLevelUp;

  return (
    <div className={`sheet ${saving ? "saving" : ""}`}>
      <div className="sheet-head">
        <div>
          <h3>{c.name}</h3>
          <div className="muted">
            Level {c.level} {c.race} {c.class}
            {c.background && ` · ${c.background}`}
          </div>
          <div className="muted small">
            {(c.xp ?? 0).toLocaleString()} XP
            {c.level < 20 && ` / ${XP_THRESHOLDS[c.level - 1].toLocaleString()} for level ${c.level + 1}`}
          </div>
          {c.level < 20 && <div className={`xpbar ${xpReady ? "ready" : ""}`}><div style={{ width: `${xpPct}%` }} /></div>}
        </div>
        <div className="sheet-actions">
          <button className="link" onClick={() => setEditing(true)}>Edit</button>
          <button className="link" onClick={() => setCreating(true)} title="Build a new level 1 character step by step">New…</button>
        </div>
      </div>
      {creating && (
        <CharacterWizard
          onClose={() => setCreating(false)}
          onDone={async (next) => {
            if (!confirm(`Replace ${c.name} with ${next.name} in this campaign?`)) return;
            await onSave(next);
            setCreating(false);
          }}
        />
      )}

      {canLevel && (
        <div className="lu-block">
          <button
            className={`lu-btn ${xpReady ? "primary lu-ready" : ""}`}
            disabled={c.level >= 20 || wait}
            onClick={() => setLevelUp("apply")}
            title={c.level >= 20 ? "Level 20 is the highest level" : "Choose what the next level brings"}
          >
            {xpReady ? `Level up to ${c.level + 1}` : "Level up"}
          </button>
          {xpNeeded !== null && !xpReady && (
            <div className="lu-note">
              {(xpNeeded - (c.xp ?? 0)).toLocaleString()} XP short of level {c.level + 1}. Your DM may level you at a milestone, so you can go ahead anyway.
            </div>
          )}
          {openLevel && (
            <div className="lu-pending">
              <div className="sp">
                <strong>Level {openLevel.level} reached.</strong>
                <br />
                <span className="muted small">
                  Still to choose: {Object.keys(openLevel.open).map((k) => OPEN_LABELS[k] ?? k).join(", ")}.
                  {(c.pending_levelup ?? []).length > 1 && ` (${(c.pending_levelup ?? []).length} levels are waiting.)`}
                </span>
              </div>
              <button className="primary" disabled={wait} onClick={() => setLevelUp("resolve")}>Finish level-up</button>
            </div>
          )}
        </div>
      )}
      {levelUp && campaignId && onLevelUp && (
        <LevelUpDialog campaignId={campaignId} character={c} mode={levelUp} onSubmit={onLevelUp} onClose={() => setLevelUp(null)} locked={wait || turnBusy} />
      )}

      <div className="vitals">
        <div className="vital"><span>AC</span><strong>{c.ac}</strong></div>
        <div className="vital"><span>Speed</span><strong>{c.speed}</strong></div>
        <div className="vital"><span>Prof</span><strong>{fmt(prof(c.level))}</strong></div>
        <div className="vital"><span>Init</span><strong>{fmt(mod(c.abilities.dexterity))}</strong></div>
      </div>

      <div className={`hp-box ${c.hp <= 0 || c.dead ? "dying" : ""} ${c.hp <= 0 && c.stable && !c.dead ? "stable" : ""}`}>
        <div className="hp-row">
          <span className="hp-label">HP <StateTag c={c} /></span>
          <strong className="hp-value">
            {c.hp} / {c.max_hp}
            {c.temp_hp > 0 && <span className="temp"> +{c.temp_hp}</span>}
          </strong>
        </div>
        <div className="hp-bar"><div style={{ width: `${hpPct}%` }} className={hpPct <= 25 ? "low" : ""} /></div>
        <DeathSaves c={c} onSave={wait ? undefined : save} />
        {!c.dead && (
        <div className="hp-controls">
          <button onClick={() => adjustHp(-1)} disabled={!amount || wait}>Damage</button>
          <input
            type="number"
            min={0}
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && adjustHp(-1)}
            placeholder="0"
          />
          <button onClick={() => adjustHp(1)} disabled={!amount || wait}>Heal</button>
        </div>
        )}
        <HitDiceRow c={c} onSave={wait ? undefined : save} />
      </div>
      {error && <div className="error-banner small">{error}</div>}
      {notes.length > 0 && (
        <div className="notice-banner small" role="status">
          <b>Your sheet was updated:</b>
          <ul>{notes.map((n, i) => <li key={i}>{n}</li>)}</ul>
          {onDismissNotes && <button className="link" onClick={onDismissNotes}>Dismiss</button>}
        </div>
      )}
      <ResourcesBlock c={c} onSave={save} run={run} busy={wait} onRest={setRest} />
      {rest === "short" && <ShortRestDialog c={c} run={run} onClose={() => setRest(null)} />}
      {rest === "long" && <LongRestDialog c={c} run={run} onClose={() => setRest(null)} />}

      <div className="abilities">
        {ABILITIES.map((a) => (
          <div key={a} className="ability">
            <span>{a.slice(0, 3).toUpperCase()}</span>
            <strong>{fmt(mod(c.abilities[a]))}</strong>
            <small>{c.abilities[a]}</small>
          </div>
        ))}
      </div>

      <h4>Saving throws</h4>
      <ul className="mods">
        {ABILITIES.map((a) => (
          <li key={a} className={c.save_proficiencies.includes(a) ? "prof" : ""}>
            <span>{a.charAt(0).toUpperCase() + a.slice(1)}</span>
            <span>{fmt(saveMod(c, a))}</span>
          </li>
        ))}
      </ul>

      <h4>Skills</h4>
      <ul className="mods">
        {Object.keys(SKILLS).map((s) => (
          <li key={s} className={c.skill_proficiencies.includes(s) || c.skill_expertise.includes(s) ? "prof" : ""}>
            <span>{s.replace(/\b\w/g, (x) => x.toUpperCase())}</span>
            <span>{fmt(skillMod(c, s))}</span>
          </li>
        ))}
      </ul>

      <h4>Attacks</h4>
      <ul className="attacks">
        {c.attacks.map((a, i) => (
          <li key={i}>
            <strong>{a.name}</strong> {fmt(a.to_hit)} · {a.damage} {a.damage_type}
            {a.notes && <div className="muted">{a.notes}</div>}
          </li>
        ))}
      </ul>

      <div className="res-head">
        <h4>Conditions</h4>
        <span className="small muted cnt">
          Exhaustion
          <Stepper value={c.exhaustion ?? 0} max={6} label="exhaustion" disabled={wait} onChange={(n) => save({ ...c, exhaustion: n })} />
        </span>
      </div>
      <div className="conditions">
        {CONDITIONS.map((name) => (
          <button
            key={name}
            className={`chip ${c.conditions.includes(name) ? "on" : ""}`}
            disabled={wait}
            onClick={() => toggleCondition(name)}
          >
            {name}
          </button>
        ))}
      </div>

      {c.features.length > 0 && (
        <>
          <h4>Features</h4>
          <ul className="plain">{c.features.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </>
      )}
      {c.spells.length > 0 && (
        <>
          <h4>Spells</h4>
          <ul className="plain">{c.spells.map((f, i) => <li key={i}>{f}</li>)}</ul>
        </>
      )}
      {(c.library_options ?? []).length > 0 && (
        <div className="libopts">
          <h4>Guidebook options</h4>
          {c.library_options!.map((o, i) => (
            <div className="sheetrow" key={i}>
              <span>{o.name} <SourceTag source={o.source} title={`${o.book}${o.page ? `, p. ${o.page}` : ""}`} /> <span className="muted small">{o.kind}</span></span>
              {o.dm_adjudicates && <DmBadge />}
            </div>
          ))}
        </div>
      )}
      <h4>Inventory · {+(c.gold ?? 0).toFixed(2)} gp</h4>
      <ul className="plain">{c.inventory.map((f, i) => <li key={i}>{f}</li>)}</ul>
      {c.languages.length > 0 && <p className="muted">Languages: {c.languages.join(", ")}</p>}
      {c.backstory && (
        <>
          <h4>Backstory{c.background ? ` · ${c.background}` : ""}</h4>
          {c.backstory.length > 300 ? (
            <details className="backstory-long">
              <summary>{c.backstory.slice(0, 140).trim()}… <span className="muted small">(show all)</span></summary>
              <p className="backstory">{c.backstory}</p>
            </details>
          ) : (
            <p className="backstory">{c.backstory}</p>
          )}
        </>
      )}
    </div>
  );
}

/** Set one level's slot maximum; remaining is clamped to it (a new level starts full). */
function withSlotMax(slots: SpellSlots[], level: number, max: number): SpellSlots[] {
  const rest = slots.filter((s) => s.level !== level);
  if (max <= 0) return rest;
  const had = slots.find((s) => s.level === level);
  const next = { level, max, remaining: had ? Math.min(max, had.remaining + Math.max(0, max - had.max)) : max };
  return [...rest, next].sort((a, b) => a.level - b.level);
}

const lines = (xs: string[]) => xs.join("\n");
const unlines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

function CharacterEditor({
  character,
  onSave,
  onCancel,
}: {
  character: Character;
  onSave: (c: Character, base: Character) => Promise<void>;
  onCancel: () => void;
}) {
  const [c, setC] = useState<Character>(character);
  const [base, setBase] = useState<Character>(character); // what the edit started from: only changes are written
  const [saving, setSaving] = useState(false);
  // A sheet that changed behind the editor's back (a script, another tab) replaces the form only while the form
  // has no unsaved edits; otherwise the player's typing stays, and Save writes just those fields over the latest sheet.
  const dirty = useMemo(() => JSON.stringify(c) !== JSON.stringify(base), [c, base]);
  const sheetChanged = dirty && JSON.stringify(character) !== JSON.stringify(base);
  useEffect(() => {
    if (dirty) return;
    if (JSON.stringify(character) === JSON.stringify(base)) return;
    setC(character);
    setBase(character);
  }, [character, dirty, base]);
  const reload = () => {
    setC(character);
    setBase(character);
  };

  const set = <K extends keyof Character>(k: K, v: Character[K]) => setC((p) => ({ ...p, [k]: v }));
  const num = (v: string) => (v === "" ? 0 : parseInt(v, 10) || 0);
  const toggle = (k: "skill_proficiencies" | "save_proficiencies", v: string) =>
    set(k, c[k].includes(v) ? c[k].filter((x) => x !== v) : [...c[k], v]);
  const setRes = (i: number, patch: Partial<Resource>) =>
    setC((p) => ({
      ...p,
      resources: resourcesOf(p).map((r, j) => {
        if (j !== i) return r;
        const next = { ...r, ...patch };
        return { ...next, remaining: patch.max !== undefined && patch.max > r.max ? next.remaining + (patch.max - r.max) : Math.min(next.remaining, next.max) };
      }),
    }));
  const setAttack = (i: number, patch: Partial<Attack>) =>
    set("attacks", c.attacks.map((a, j) => (j === i ? { ...a, ...patch } : a)));

  return (
    <form
      className="sheet editor"
      onSubmit={async (e) => {
        e.preventDefault();
        setSaving(true);
        try {
          await onSave(c, base);
        } finally {
          setSaving(false);
        }
      }}
    >
      {sheetChanged && (
        <div className="notice-banner" role="status">
          Sheet changed elsewhere. <button type="button" className="link" onClick={reload}>Reload form</button> (your edits are discarded), or Save to write only your edits over the new sheet.
        </div>
      )}
      <div className="grid2">
        <label>Name<input value={c.name} onChange={(e) => set("name", e.target.value)} /></label>
        <label>Race<input value={c.race} onChange={(e) => set("race", e.target.value)} /></label>
        <label>Class<input value={c.class} onChange={(e) => set("class", e.target.value)} /></label>
        <label>Level<input type="number" min={1} max={20} value={c.level} onChange={(e) => set("level", Math.min(20, Math.max(1, num(e.target.value))))} /></label>
        <label>XP<input type="number" min={0} value={c.xp} onChange={(e) => set("xp", Math.max(0, num(e.target.value)))} /></label>
        <label>Background<input value={c.background} onChange={(e) => set("background", e.target.value)} /></label>
        <label>Alignment<input value={c.alignment} onChange={(e) => set("alignment", e.target.value)} /></label>
      </div>
      <div className="grid3">
        {ABILITIES.map((a) => (
          <label key={a}>
            {a.slice(0, 3).toUpperCase()}
            <input type="number" min={1} max={30} value={c.abilities[a]} onChange={(e) => set("abilities", { ...c.abilities, [a]: num(e.target.value) })} />
          </label>
        ))}
      </div>
      <div className="grid3">
        <label>Max HP<input type="number" value={c.max_hp} onChange={(e) => set("max_hp", num(e.target.value))} /></label>
        <label>HP<input type="number" value={c.hp} onChange={(e) => set("hp", num(e.target.value))} /></label>
        <label>Temp HP<input type="number" value={c.temp_hp} onChange={(e) => set("temp_hp", num(e.target.value))} /></label>
        <label>AC<input type="number" value={c.ac} onChange={(e) => set("ac", num(e.target.value))} /></label>
        <label>Speed<input type="number" value={c.speed} onChange={(e) => set("speed", num(e.target.value))} /></label>
        <label>Gold<input type="number" step="0.1" value={c.gold} onChange={(e) => set("gold", parseFloat(e.target.value) || 0)} /></label>
      </div>
      <div className="grid3">
        <label>Hit dice<input value={c.hit_dice} onChange={(e) => set("hit_dice", e.target.value)} /></label>
        <label>Dice spent<input type="number" min={0} value={c.hit_dice_spent ?? 0} onChange={(e) => set("hit_dice_spent", Math.max(0, num(e.target.value)))} /></label>
        <label>Exhaustion<input type="number" min={0} max={6} value={c.exhaustion ?? 0} onChange={(e) => set("exhaustion", Math.min(6, Math.max(0, num(e.target.value))))} /></label>
      </div>
      <div className="checks">
        <label className="check"><input type="checkbox" checked={!!c.stable} onChange={(e) => set("stable", e.target.checked)} /> Stable at 0 HP</label>
        <label className="check"><input type="checkbox" checked={!!c.dead} onChange={(e) => set("dead", e.target.checked)} /> Dead</label>
      </div>

      <h4>Resources</h4>
      <div className="small muted">Spell slots (max per level, 1st to 9th)</div>
      <div className="slot-grid">
        {Array.from({ length: 9 }, (_, i) => i + 1).map((lv) => (
          <input
            key={lv}
            type="number"
            min={0}
            max={9}
            aria-label={`Level ${lv} slots`}
            title={`Level ${lv} slots`}
            value={slotsOf(c).find((s) => s.level === lv)?.max ?? ""}
            onChange={(e) => set("spell_slots", withSlotMax(slotsOf(c), lv, num(e.target.value)))}
          />
        ))}
      </div>
      <label className="check">
        <input type="checkbox" checked={!!c.pact_magic} onChange={(e) => set("pact_magic", e.target.checked)} />
        Pact magic (slots recharge on a short rest)
      </label>
      <div className="small muted">Limited-use features (name, max, recharge, pool)</div>
      {resourcesOf(c).map((r, i) => (
        <div key={i} className="resource-row">
          <input value={r.name} placeholder="Name" onChange={(e) => setRes(i, { name: e.target.value })} />
          <input type="number" min={0} value={r.max} title="Max" onChange={(e) => setRes(i, { max: Math.max(0, num(e.target.value)) })} />
          <select value={r.recharge} title="Recharges on" onChange={(e) => setRes(i, { recharge: e.target.value as Resource["recharge"] })}>
            <option value="short">short</option>
            <option value="long">long</option>
          </select>
          <label className="check"><input type="checkbox" checked={r.pool} onChange={(e) => setRes(i, { pool: e.target.checked })} />pool</label>
          <button type="button" className="link" onClick={() => set("resources", resourcesOf(c).filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button
        type="button"
        className="link"
        onClick={() => set("resources", [...resourcesOf(c), { name: "", max: 1, remaining: 1, recharge: "long", pool: false }])}
      >
        + Add feature
      </button>

      <h4>Saving throw proficiencies</h4>
      <div className="checks">
        {ABILITIES.map((a) => (
          <label key={a} className="check">
            <input type="checkbox" checked={c.save_proficiencies.includes(a)} onChange={() => toggle("save_proficiencies", a)} />
            {a.charAt(0).toUpperCase() + a.slice(1)}
          </label>
        ))}
      </div>
      <h4>Skill proficiencies</h4>
      <div className="checks">
        {Object.keys(SKILLS).map((s) => (
          <label key={s} className="check">
            <input type="checkbox" checked={c.skill_proficiencies.includes(s)} onChange={() => toggle("skill_proficiencies", s)} />
            {s.replace(/\b\w/g, (x) => x.toUpperCase())}
          </label>
        ))}
      </div>

      <h4>Attacks</h4>
      {c.attacks.map((a, i) => (
        <div key={i} className="attack-row">
          <input value={a.name} placeholder="Name" onChange={(e) => setAttack(i, { name: e.target.value })} />
          <input type="number" value={a.to_hit} title="To hit" onChange={(e) => setAttack(i, { to_hit: num(e.target.value) })} />
          <input value={a.damage} placeholder="1d8+3" onChange={(e) => setAttack(i, { damage: e.target.value })} />
          <input value={a.damage_type} placeholder="type" onChange={(e) => setAttack(i, { damage_type: e.target.value })} />
          <button type="button" className="link" onClick={() => set("attacks", c.attacks.filter((_, j) => j !== i))}>✕</button>
        </div>
      ))}
      <button
        type="button"
        className="link"
        onClick={() => set("attacks", [...c.attacks, { name: "", to_hit: 0, damage: "1d6", damage_type: "", notes: "" }])}
      >
        + Add attack
      </button>

      <label>Features (one per line)<textarea rows={4} value={lines(c.features)} onChange={(e) => set("features", unlines(e.target.value))} /></label>
      <label>Spells (one per line)<textarea rows={3} value={lines(c.spells)} onChange={(e) => set("spells", unlines(e.target.value))} /></label>
      <label>Inventory (one per line)<textarea rows={5} value={lines(c.inventory)} onChange={(e) => set("inventory", unlines(e.target.value))} /></label>
      <label>Languages (one per line)<textarea rows={2} value={lines(c.languages)} onChange={(e) => set("languages", unlines(e.target.value))} /></label>
      <label>Backstory<textarea rows={4} value={c.backstory} onChange={(e) => set("backstory", e.target.value)} /></label>

      <div className="form-actions">
        <button type="button" onClick={onCancel}>Cancel</button>
        <button type="submit" className="primary" disabled={saving}>Save character</button>
      </div>
    </form>
  );
}
