import { useEffect, useState } from "react";
import { CharacterWizard } from "./CharacterWizard";
import { ABILITIES, SKILLS, type Ability, type Attack, type Character } from "../types";

const CONDITIONS = [
  "Blinded", "Charmed", "Deafened", "Exhaustion", "Frightened", "Grappled", "Incapacitated",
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

interface Props {
  character: Character;
  onSave: (c: Character) => Promise<void>;
}

export function CharacterPanel({ character, onSave }: Props) {
  const [editing, setEditing] = useState(false);
  const [creating, setCreating] = useState(false);
  const [amount, setAmount] = useState("");
  const c = character;

  const adjustHp = (sign: 1 | -1) => {
    const n = parseInt(amount, 10);
    if (!n || n < 0) return;
    let { hp, temp_hp } = c;
    if (sign < 0) {
      const absorbed = Math.min(temp_hp, n);
      temp_hp -= absorbed;
      hp = Math.max(0, hp - (n - absorbed));
    } else {
      hp = Math.min(c.max_hp, hp + n);
    }
    setAmount("");
    onSave({ ...c, hp, temp_hp });
  };

  const toggleCondition = (name: string) => {
    const has = c.conditions.includes(name);
    onSave({ ...c, conditions: has ? c.conditions.filter((x) => x !== name) : [...c.conditions, name] });
  };

  if (editing) {
    return (
      <CharacterEditor
        character={c}
        onCancel={() => setEditing(false)}
        onSave={async (next) => {
          await onSave(next);
          setEditing(false);
        }}
      />
    );
  }

  const hpPct = Math.max(0, Math.min(100, (c.hp / Math.max(1, c.max_hp)) * 100));

  return (
    <div className="sheet">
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

      <div className="vitals">
        <div className="vital"><span>AC</span><strong>{c.ac}</strong></div>
        <div className="vital"><span>Speed</span><strong>{c.speed}</strong></div>
        <div className="vital"><span>Prof</span><strong>{fmt(prof(c.level))}</strong></div>
        <div className="vital"><span>Init</span><strong>{fmt(mod(c.abilities.dexterity))}</strong></div>
      </div>

      <div className="hp-box">
        <div className="hp-row">
          <span className="hp-label">HP</span>
          <strong className="hp-value">
            {c.hp} / {c.max_hp}
            {c.temp_hp > 0 && <span className="temp"> +{c.temp_hp}</span>}
          </strong>
        </div>
        <div className="hp-bar"><div style={{ width: `${hpPct}%` }} className={hpPct <= 25 ? "low" : ""} /></div>
        <div className="hp-controls">
          <button onClick={() => adjustHp(-1)} disabled={!amount}>Damage</button>
          <input
            type="number"
            min={0}
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && adjustHp(-1)}
            placeholder="0"
          />
          <button onClick={() => adjustHp(1)} disabled={!amount}>Heal</button>
        </div>
      </div>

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

      <h4>Conditions</h4>
      <div className="conditions">
        {CONDITIONS.map((name) => (
          <button
            key={name}
            className={`chip ${c.conditions.includes(name) ? "on" : ""}`}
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
      <h4>Inventory · {+(c.gold ?? 0).toFixed(2)} gp</h4>
      <ul className="plain">{c.inventory.map((f, i) => <li key={i}>{f}</li>)}</ul>
      {c.languages.length > 0 && <p className="muted">Languages: {c.languages.join(", ")}</p>}
      {c.backstory && (
        <>
          <h4>Backstory</h4>
          <p className="backstory">{c.backstory}</p>
        </>
      )}
    </div>
  );
}

const lines = (xs: string[]) => xs.join("\n");
const unlines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

function CharacterEditor({
  character,
  onSave,
  onCancel,
}: {
  character: Character;
  onSave: (c: Character) => Promise<void>;
  onCancel: () => void;
}) {
  const [c, setC] = useState<Character>(character);
  const [saving, setSaving] = useState(false);
  useEffect(() => setC(character), [character]);

  const set = <K extends keyof Character>(k: K, v: Character[K]) => setC((p) => ({ ...p, [k]: v }));
  const num = (v: string) => (v === "" ? 0 : parseInt(v, 10) || 0);
  const toggle = (k: "skill_proficiencies" | "save_proficiencies", v: string) =>
    set(k, c[k].includes(v) ? c[k].filter((x) => x !== v) : [...c[k], v]);
  const setAttack = (i: number, patch: Partial<Attack>) =>
    set("attacks", c.attacks.map((a, j) => (j === i ? { ...a, ...patch } : a)));

  return (
    <form
      className="sheet editor"
      onSubmit={async (e) => {
        e.preventDefault();
        setSaving(true);
        try {
          await onSave(c);
        } finally {
          setSaving(false);
        }
      }}
    >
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
      <label>Hit dice<input value={c.hit_dice} onChange={(e) => set("hit_dice", e.target.value)} /></label>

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
