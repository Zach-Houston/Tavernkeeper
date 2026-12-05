import { useState } from "react";
import type { Character, Resource, SheetActionBody, SheetActionResult, SpellSlots } from "../types";
import { Modal } from "./Dialogs";

/** Sends a sheet action to the backend; resolves with the result (ok false means refused). */
export type SheetRunner = (body: SheetActionBody) => Promise<SheetActionResult>;

const UNLIMITED = 99;
const ORD: Record<number, string> = { 1: "1st", 2: "2nd", 3: "3rd" };
export const ordinal = (n: number) => ORD[n] ?? `${n}th`;
const mod = (score: number) => Math.floor((score - 10) / 2);

// The rules fields are optional on purpose: sheets saved by older versions don't have them.
export const slotsOf = (c: Character): SpellSlots[] => c.spell_slots ?? [];
export const resourcesOf = (c: Character): Resource[] => c.resources ?? [];
export const savesOf = (c: Character) => c.death_saves ?? { successes: 0, failures: 0 };

export function hitDice(c: Character): { total: number; sides: number; spent: number; left: number } {
  const m = /^\s*(\d+)d(\d+)\s*$/.exec(c.hit_dice ?? "");
  const total = m ? Number(m[1]) : c.level;
  const sides = m ? Number(m[2]) : 8;
  const spent = Math.min(total, Math.max(0, c.hit_dice_spent ?? 0));
  return { total, sides, spent, left: total - spent };
}

/** 0 HP and not dead or stable: rolling death saves. */
export const isDying = (c: Character) => c.hp <= 0 && !c.dead && !c.stable;

function Pip({ on, kind = "", square, title, onClick, disabled }: {
  on: boolean;
  disabled?: boolean;
  kind?: "" | "s" | "f";
  square?: boolean;
  title?: string;
  onClick?: () => void;
}) {
  return (
    <button
      type="button"
      className={`pip ${kind} ${square ? "sq" : ""} ${on ? "" : "spent"}`}
      title={title}
      aria-pressed={on}
      disabled={disabled}
      onClick={onClick}
    />
  );
}

function Pips({ max, left, onChange, kind = "", square, noun = "left" }: {
  max: number;
  left: number;
  onChange?: (n: number) => void;
  kind?: "" | "s" | "f";
  square?: boolean;
  noun?: string;
}) {
  return (
    <span className="pips">
      {Array.from({ length: max }, (_, i) => {
        const on = i < left;
        return (
          <Pip
            key={i}
            on={on}
            kind={kind}
            square={square}
            title={onChange ? `${left} of ${max} ${noun}. Click to ${on ? "spend" : "restore"} one` : `${left} of ${max} ${noun}`}
            disabled={!onChange}
            onClick={() => onChange?.(on ? left - 1 : left + 1)}
          />
        );
      })}
    </span>
  );
}

function Stepper({ value, min = 0, max, onChange, label, disabled = false }: {
  value: number;
  min?: number;
  max?: number;
  onChange: (n: number) => void;
  label: string;
  disabled?: boolean;
}) {
  return (
    <span className="cnt">
      <button type="button" className="step" aria-label={`Decrease ${label}`} disabled={disabled || value <= min} onClick={() => onChange(value - 1)}>−</button>
      <strong>{value}</strong>
      <button type="button" className="step" aria-label={`Increase ${label}`} disabled={disabled || (max !== undefined && value >= max)} onClick={() => onChange(value + 1)}>+</button>
    </span>
  );
}

export { Stepper };

export function HitDiceRow({ c, onSave }: { c: Character; onSave?: (c: Character) => void }) {
  const hd = hitDice(c);
  return (
    <div className="hd">
      <span>Hit dice (d{hd.sides})</span>
      <Pips max={Math.min(hd.total, 20)} left={hd.left} square noun="hit dice left"
        onChange={onSave && ((n) => onSave({ ...c, hit_dice_spent: Math.max(0, Math.min(hd.total, hd.total - n)) }))} />
      <span>{hd.left}/{hd.total}</span>
    </div>
  );
}

/** The HP box's death-save section: dying dots, a stable note, or a dead line. */
export function DeathSaves({ c, onSave }: { c: Character; onSave?: (c: Character) => void }) {
  if (c.dead) return <div className="small muted">{c.name} has died. Rewind still works.</div>;
  if (c.hp > 0) return null;
  if (c.stable) return <div className="small muted">Unconscious but not dying. Healing brings them back.</div>;
  const ds = savesOf(c);
  return (
    <div className="ds">
      <span>Successes</span>
      <Pips max={3} left={ds.successes} kind="s" noun="successes" onChange={onSave && ((n) => onSave(
        n >= 3 ? { ...c, stable: true, death_saves: { successes: 0, failures: 0 } } : { ...c, death_saves: { ...ds, successes: n } }))} />
      <span>Failures</span>
      <Pips max={3} left={ds.failures} kind="f" noun="failures" onChange={onSave && ((n) => onSave(
        n >= 3
          ? { ...c, dead: true, stable: false, concentration: "", death_saves: { ...ds, failures: 3 },
              conditions: c.conditions.includes("Unconscious") ? c.conditions : [...c.conditions, "Unconscious"] }
          : { ...c, death_saves: { ...ds, failures: n } }))} />
    </div>
  );
}

export function StateTag({ c }: { c: Character }) {
  if (c.dead) return <span className="tag">DEAD</span>;
  if (c.hp > 0) return null;
  return c.stable ? <span className="tag stable">STABLE</span> : <span className="tag">DYING</span>;
}

function ResourceLine({ r, onChange, disabled = false }: { r: Resource; onChange: (n: number) => void; disabled?: boolean }) {
  const recharge = <i>{r.recharge} rest</i>;
  if (r.max >= UNLIMITED) {
    return <div className="res-line"><span className="lbl">{r.name}<i>unlimited</i></span><span className="num">∞</span></div>;
  }
  if (r.pool || r.max > 6) {
    const pct = r.max ? Math.max(0, Math.min(100, (r.remaining / r.max) * 100)) : 0;
    return (
      <div className="res-line">
        <span className="lbl" title={`${r.name}, ${r.recharge} rest`} style={{ flex: "none" }}>{r.name}</span>
        <span className="pool" title={`${r.remaining} of ${r.max}`}><div style={{ width: `${pct}%` }} /></span>
        <span className="cnt">
          <button type="button" className="step" aria-label={`Spend ${r.name}`} disabled={disabled || r.remaining <= 0} onClick={() => onChange(r.remaining - 1)}>−</button>
          <strong>{r.remaining}/{r.max}</strong>
          <button type="button" className="step" aria-label={`Restore ${r.name}`} disabled={disabled || r.remaining >= r.max} onClick={() => onChange(r.remaining + 1)}>+</button>
        </span>
      </div>
    );
  }
  return (
    <div className="res-line">
      <span className="lbl">{r.name}{recharge}</span>
      <Pips max={r.max} left={r.remaining} square onChange={disabled ? undefined : onChange} />
      <span className="num">{r.remaining}/{r.max}</span>
    </div>
  );
}

export function ConcentrationBanner({ name, onEnd }: { name: string; onEnd: () => void }) {
  return (
    <div className="conc">
      Concentrating: <b>{name}</b>
      <button type="button" className="x" title="End concentration" aria-label="End concentration" onClick={onEnd}>✕</button>
    </div>
  );
}

interface BlockProps {
  c: Character;
  onSave: (c: Character) => void;
  run: SheetRunner;
  busy: boolean;
  onRest: (kind: "short" | "long") => void;
}

/** Spell slots, limited-use features, concentration and the rest buttons. */
export function ResourcesBlock({ c, onSave, run, busy, onRest }: BlockProps) {
  const slots = slotsOf(c);
  const resources = resourcesOf(c);
  const setSlot = (level: number, remaining: number) =>
    onSave({ ...c, spell_slots: slots.map((s) => (s.level === level ? { ...s, remaining: Math.max(0, Math.min(s.max, remaining)) } : s)) });
  const setRes = (index: number, remaining: number) =>
    onSave({ ...c, resources: resources.map((r, i) => (i === index ? { ...r, remaining: Math.max(0, Math.min(r.max, remaining)) } : r)) });
  const longBlocked = c.dead ? "The hero is dead" : c.hp <= 0 ? "Needs at least 1 HP" : "";

  return (
    <>
      <div className="res-head">
        <h4>Resources</h4>
        <div className="btns">
          <button type="button" disabled={busy || c.dead} title={c.dead ? "The hero is dead" : "Short rest"} onClick={() => onRest("short")}>Short rest</button>
          <button type="button" disabled={busy || !!longBlocked} title={longBlocked || "Long rest"} onClick={() => onRest("long")}>Long rest</button>
        </div>
      </div>
      {longBlocked && !c.dead && <div className="small muted">Long rest needs at least 1 HP.</div>}
      <div className="res-box">
        {c.concentration && (
          <ConcentrationBanner name={c.concentration} onEnd={() => { void run({ action: "end_concentration" }).catch(() => undefined); }} />
        )}
        {slots.length > 0 && (
          <>
            <div className="res-line">
              <span className="lbl">{c.pact_magic ? "Pact slots" : "Spell slots"}{c.pact_magic && <i>short rest</i>}</span>
            </div>
            {slots.map((s) => (
              <div className="res-line" key={s.level}>
                <span className="lbl lvl">{ordinal(s.level)}</span>
                <Pips max={s.max} left={s.remaining} onChange={busy ? undefined : (n) => setSlot(s.level, n)} noun={`${ordinal(s.level)}-level slots left`} />
                <span className="num" style={{ marginLeft: "auto" }}>{s.remaining}/{s.max}</span>
              </div>
            ))}
          </>
        )}
        {slots.length > 0 && resources.length > 0 && <div className="sep" />}
        {resources.map((r, i) => <ResourceLine key={i} r={r} disabled={busy} onChange={(n) => setRes(i, n)} />)}
        {slots.length === 0 && resources.length === 0 && !c.concentration && (
          <div className="small muted">No spell slots or limited-use features. Rests still restore HP and hit dice.</div>
        )}
      </div>
    </>
  );
}

// --- status strip above the chat --------------------------------------------------------------

export function StatusStrip({ c, run }: { c: Character; run: SheetRunner }) {
  const ds = savesOf(c);
  const [err, setErr] = useState<string | null>(null);
  const endConcentration = () => {
    setErr(null);
    run({ action: "end_concentration" })
      .then((out) => { if (!out.ok) setErr(out.text); })
      .catch((e) => setErr(String((e as Error).message)));
  };
  if (c.dead) {
    return <div className="status-strip dying"><span className="state bad">{c.name} has died</span><span className="sp" /><span className="muted small">Rewind can undo it</span></div>;
  }
  if (c.hp <= 0) {
    if (c.stable) {
      return <div className="status-strip stable"><span className="state">{c.name} is stable</span><span className="sp" /><span className="muted small">Unconscious at 0 HP; healing wakes them</span></div>;
    }
    return (
      <div className="status-strip dying">
        <span className="state bad">{c.name} is dying</span>
        <span className="ds">
          <span className="pips" title="Successes">{[0, 1, 2].map((i) => <Pip key={i} on={i < ds.successes} kind="s" disabled />)}</span>
          <span className="pips" title="Failures">{[0, 1, 2].map((i) => <Pip key={i} on={i < ds.failures} kind="f" disabled />)}</span>
        </span>
        <span className="sp" />
        <span className="muted small">{ds.successes} {ds.successes === 1 ? "success" : "successes"} · {ds.failures} {ds.failures === 1 ? "failure" : "failures"}</span>
      </div>
    );
  }
  if (c.concentration) {
    return (
      <div className="status-strip">
        <span className="conc" style={{ padding: "1px 10px" }}>Concentrating: <b>{c.concentration}</b></span>
        <span className="sp" />
        <span className="muted small">ends on a failed CON save, a new concentration spell, or 0 HP</span>
        <button type="button" className="link" title="End concentration" onClick={endConcentration}>End ✕</button>
        {err && <span className="small" style={{ color: "var(--bad)" }}>{err}</span>}
      </div>
    );
  }
  return null;
}

// --- rest dialogs -----------------------------------------------------------------------------

const frac = (a: number, b: number) => `${a}/${b}`;

/** What a long rest will change, mirroring backend/app/rules.py long_rest. */
export function longRestPreview(c: Character): string[] {
  const out: string[] = [];
  if (c.hp < c.max_hp) out.push(`HP ${c.hp} → ${c.max_hp}`);
  if (c.temp_hp > 0) out.push("Temp HP cleared");
  const hd = hitDice(c);
  const regain = Math.min(hd.spent, Math.max(1, Math.floor(hd.total / 2)));
  if (regain) out.push(`Hit dice ${frac(hd.left, hd.total)} → ${frac(hd.left + regain, hd.total)} (regains up to half, min 1)`);
  const slots = slotsOf(c).filter((s) => s.remaining < s.max);
  if (slots.length) out.push("Spell slots: " + slots.map((s) => `${ordinal(s.level)} ${frac(s.remaining, s.max)} → ${frac(s.max, s.max)}`).join(", "));
  for (const r of resourcesOf(c)) if (r.remaining < r.max && r.max < UNLIMITED) out.push(`${r.name} ${frac(r.remaining, r.max)} → ${frac(r.max, r.max)}`);
  if (c.concentration) out.push(`Concentration on ${c.concentration} ends`);
  const ds = savesOf(c);
  if (ds.successes || ds.failures || c.stable) out.push("Death saves reset");
  if ((c.exhaustion ?? 0) > 0) out.push(`Exhaustion ${c.exhaustion} → ${c.exhaustion - 1}`);
  return out;
}

/** What finishing a short rest will refill, mirroring rules.short_rest. */
export function shortRestPreview(c: Character): string[] {
  const out: string[] = [];
  for (const r of resourcesOf(c)) {
    if (r.recharge === "short" && r.remaining < r.max && r.max < UNLIMITED) out.push(`${r.name} ${frac(r.remaining, r.max)} → ${frac(r.max, r.max)}`);
  }
  if (c.pact_magic) {
    for (const s of slotsOf(c)) if (s.remaining < s.max) out.push(`Pact slots (${ordinal(s.level)}) ${frac(s.remaining, s.max)} → ${frac(s.max, s.max)}`);
  }
  if (c.concentration) out.push(`Concentration on ${c.concentration} ends`);
  return out;
}

function HpMini({ c }: { c: Character }) {
  const pct = Math.max(0, Math.min(100, (c.hp / Math.max(1, c.max_hp)) * 100));
  return (
    <div className="hp-box">
      <div className="hp-row"><span className="hp-label">HP</span><strong className="hp-value">{c.hp} / {c.max_hp}</strong></div>
      <div className="hp-bar"><div style={{ width: `${pct}%` }} className={pct <= 25 ? "low" : ""} /></div>
    </div>
  );
}

export function ShortRestDialog({ c, run, onClose }: { c: Character; run: SheetRunner; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<{ text: string; ok: boolean }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [recover, setRecover] = useState<Record<number, number>>({});
  const hd = hitDice(c);
  const con = mod(c.abilities?.constitution ?? 10);

  const isWizard = c.class.trim().toLowerCase() === "wizard";
  const ar = resourcesOf(c).find((r) => r.name.toLowerCase() === "arcane recovery");
  const budget = c.arcane_budget ?? 0; // from the backend, which owns the rule
  const eligible = slotsOf(c).filter((s) => s.level <= 5 && s.max > s.remaining);
  const canRecover = isWizard && !c.pact_magic && !!ar && ar.remaining >= 1 && eligible.length > 0;
  const picked = Object.entries(recover).flatMap(([lv, n]) => Array.from({ length: n }, () => Number(lv)));
  const used = picked.reduce((a, b) => a + b, 0);

  const spendDisabled = busy || hd.left <= 0 || c.hp <= 0 || c.hp >= c.max_hp || c.dead;
  const spendWhy = hd.left <= 0 ? "No hit dice left" : c.hp <= 0 ? "Needs at least 1 HP" : c.hp >= c.max_hp ? "Already at full HP" : "";

  const guard = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  };

  const spend = () =>
    guard(async () => {
      const out = await run({ action: "spend_hit_die" });
      setLog((l) => [...l, { text: out.text, ok: out.ok }]);
    });

  const finish = () =>
    guard(async () => {
      const out = await run({ action: "short_rest", levels: picked.length ? picked : undefined });
      if (!out.ok) {
        setError(out.text);
        return;
      }
      onClose();
    });

  const preview = shortRestPreview(c);
  return (
    <Modal title={`Short rest · ${c.name}`} onClose={onClose}>
      <HitDiceRow c={c} />
      <HpMini c={c} />
      <button type="button" disabled={spendDisabled} title={spendWhy} onClick={spend}>
        Spend a hit die <span className="muted">(1d{hd.sides}{con ? ` ${con > 0 ? "+" : "−"} ${Math.abs(con)} CON` : ""})</span>
      </button>
      {log.map((l, i) => <div key={i} className={`small roll-breakdown ${l.ok ? "" : "failed"}`}>{l.text}</div>)}
      <div className="sep" />
      {canRecover && (
        <div className="small">
          <b>Arcane Recovery</b> <span className="muted">(once per day): recover slots worth up to {budget} combined level{budget === 1 ? "" : "s"}, none 6th or higher.</span>
          {eligible.map((s) => {
            const n = recover[s.level] ?? 0;
            const room = s.max - s.remaining;
            return (
              <div className="res-line" key={s.level}>
                <span className="lbl">{ordinal(s.level)}-level slot <i>{s.remaining}/{s.max} left</i></span>
                <span className="cnt">
                  <button type="button" className="step" aria-label={`Recover fewer ${ordinal(s.level)} slots`} disabled={n <= 0} onClick={() => setRecover({ ...recover, [s.level]: n - 1 })}>−</button>
                  <strong>{n}</strong>
                  <button type="button" className="step" aria-label={`Recover more ${ordinal(s.level)} slots`} disabled={n >= room || used + s.level > budget} onClick={() => setRecover({ ...recover, [s.level]: n + 1 })}>+</button>
                </span>
              </div>
            );
          })}
          <div className="muted">Chosen: {used} of {budget}</div>
        </div>
      )}
      <div className="small">
        <b>On finishing:</b>{" "}
        {preview.length || picked.length ? (
          <>
            {picked.length > 0 && <>Arcane Recovery restores {picked.map(ordinal).join(", ")}-level slot{picked.length === 1 ? "" : "s"}. </>}
            {preview.join(" · ")}
          </>
        ) : (
          <span className="muted">nothing to refill.</span>
        )}
        {!c.pact_magic && slotsOf(c).length > 0 && (
          <div className="muted">Spell slots do not refill on a short rest.</div>
        )}
      </div>
      {error && <div className="error-banner small">{error}</div>}
      <div className="form-actions">
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={busy} onClick={finish}>Finish short rest</button>
      </div>
    </Modal>
  );
}

export function LongRestDialog({ c, run, onClose }: { c: Character; run: SheetRunner; onClose: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const lines = longRestPreview(c);
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      const out = await run({ action: "long_rest" });
      if (!out.ok) setError(out.text);
      else onClose();
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal title={`Long rest · ${c.name}`} onClose={onClose}>
      {lines.length ? (
        <ul className="small rest-list">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
      ) : (
        <div className="small muted">Everything is already full.</div>
      )}
      <div className="small muted">The DM is told the hero rested on the next turn. Narrating the night is up to you and the DM.</div>
      {error && <div className="error-banner small">{error}</div>}
      <div className="form-actions">
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="primary" disabled={busy || c.hp <= 0 || c.dead} onClick={go}>Take a long rest</button>
      </div>
    </Modal>
  );
}
