import { useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  Character,
  LevelUpInfo,
  LevelUpOption,
  LevelUpPlan,
  LevelUpSlot,
  LevelUpSpec,
  SheetActionResult,
} from "../types";
import { DmBadge, DmNotice, SourceFilter, SourceTag, matchesSource } from "./GuidebookOptions";

/** The level-up dialog: a stepper with one step per decision this level has. Nothing is applied until Confirm. */

const ABILITIES = ["strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"] as const;
const ABBR: Record<string, string> = { strength: "STR", dexterity: "DEX", constitution: "CON", intelligence: "INT", wisdom: "WIS", charisma: "CHA" };
const CASTING: Record<string, string> = { wizard: "intelligence", cleric: "wisdom", druid: "wisdom", ranger: "wisdom", bard: "charisma", sorcerer: "charisma", warlock: "charisma", paladin: "charisma" };
const SPELL_KINDS = ["cantrips", "spells", "magical_secrets", "mystic_arcanum"];
const NOT_GENERIC = new Set(["hp", "subclass", "asi", "feat", "swap", "cantrip_swap", "invocation_swap", ...SPELL_KINDS]);
const SWAP_KINDS = ["swap", "cantrip_swap", "invocation_swap"];

const mod = (score: number) => Math.floor((score - 10) / 2);
const signed = (n: number) => (n >= 0 ? `+${n}` : `−${Math.abs(n)}`);
const ordinal = (n: number) => (n === 1 ? "1st" : n === 2 ? "2nd" : n === 3 ? "3rd" : `${n}th`);

/** "Sneak Attack (2d6): text" -> name, the bracketed value and the text. */
function parseFeature(line: string): { name: string; value: string; text: string } {
  const m = /^([^(:]+?)(?:\s*\(([^)]*)\))?\s*(?::\s*([\s\S]*))?$/.exec(line.trim());
  return m ? { name: m[1].trim(), value: m[2] ?? "", text: m[3] ?? "" } : { name: line, value: "", text: "" };
}

type Picks = {
  hp: "average" | "roll";
  subclass: string;
  asi: Record<string, number>;
  /** a guidebook feat instead of the ability score improvement */
  useFeat: boolean;
  feat: string;
  multi: Record<string, string[]>;
  swapDrop: string;
  swapLearn: string[];
  /** warlock: the invocation to replace and the one to learn instead */
  invDrop: string;
  invLearn: string[];
  /** warlock, optional rule beyond SRD 5.1: the cantrip to replace and the one to learn instead */
  cantDrop: string;
  cantLearn: string[];
  /** finishing a DM-granted level: optional swaps closed as they are ("Keep my invocations") */
  keep: string[];
};

interface Props {
  campaignId: number;
  character: Character;
  /** "apply" takes the next level; "resolve" settles the choices a DM-granted level left open. */
  mode: "apply" | "resolve";
  onSubmit: (mode: "apply" | "resolve", choices: Record<string, unknown>) => Promise<SheetActionResult>;
  onClose: () => void;
  /** A DM turn or another sheet write is running: Confirm waits so it can't build on a sheet about to change. */
  locked?: boolean;
  /** A hero that is not saved yet (the New campaign dialog's starting level): the plan comes from here instead of the campaign. */
  loadInfo?: () => Promise<LevelUpInfo>;
  /** Shown under the title, e.g. "Starting level 5: level 3 of 5". */
  note?: string;
}

/** The specs a fetched plan puts in front of the player for this mode. */
function specsOf(info: LevelUpInfo | null, resolving: boolean): Record<string, LevelUpSpec> {
  return (resolving ? info?.pending[0]?.choices : info?.plan?.choices) ?? {};
}

/** Keep the picks that are still legal against freshly fetched specs, drop the rest. */
function prunePicks(p: Picks, specs: Record<string, LevelUpSpec>): Picks {
  const has = (kind: string, list: "options" | "drop" | "learn", v: string) => !!specs[kind]?.[list]?.some((o) => o.value === v);
  const multi: Record<string, string[]> = {};
  for (const [k, vals] of Object.entries(p.multi)) {
    const kept = vals.filter((v) => has(k, "options", v));
    if (kept.length) multi[k] = kept.slice(0, specs[k]?.count ?? kept.length);
  }
  const asi: Record<string, number> = {};
  const total = specs.asi?.points ?? 2;
  let used = 0;
  for (const [a, n] of Object.entries(p.asi)) {
    const row = specs.asi?.abilities?.[a];
    if (row && n > 0 && (n === 1 ? row.plus1 : row.plus2) && used + n <= total) {
      asi[a] = n;
      used += n;
    }
  }
  const dropOk = !!p.swapDrop && has("swap", "drop", p.swapDrop);
  const learn = dropOk ? p.swapLearn.filter((v) => has("swap", "learn", v)).slice(0, 1) : [];
  const invDropOk = !!p.invDrop && has("invocation_swap", "drop", p.invDrop);
  const invLearn = invDropOk ? p.invLearn.filter((v) => has("invocation_swap", "learn", v)).slice(0, 1) : [];
  const cantDropOk = !!p.cantDrop && has("cantrip_swap", "drop", p.cantDrop);
  const cantLearn = cantDropOk ? p.cantLearn.filter((v) => has("cantrip_swap", "learn", v)).slice(0, 1) : [];
  return {
    ...p,
    cantDrop: cantDropOk ? p.cantDrop : "",
    cantLearn,
    invDrop: invDropOk ? p.invDrop : "",
    invLearn,
    keep: p.keep.filter((k) => !!specs[k]),
    subclass: p.subclass && has("subclass", "options", p.subclass) ? p.subclass : "",
    useFeat: p.useFeat && !!specs.feat && !!specs.asi,
    feat: p.feat && has("feat", "options", p.feat) ? p.feat : "",
    asi,
    multi,
    swapDrop: dropOk ? p.swapDrop : "",
    swapLearn: learn,
  };
}

export function LevelUpDialog({ campaignId, character, mode, onSubmit, onClose, locked = false, loadInfo, note }: Props) {
  const [info, setInfo] = useState<LevelUpInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [step, setStep] = useState(0);
  const [picks, setPicks] = useState<Picks>({ hp: "average", subclass: "", asi: {}, useFeat: false, feat: "", multi: {}, swapDrop: "", swapLearn: [], invDrop: "", invLearn: [], cantDrop: "", cantLearn: [], keep: [] });
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [refusal, setRefusal] = useState<string | null>(null);

  const resolving = mode === "resolve";

  /** Fetch the plan again; the picks that are still legal against it stay, the rest go. */
  const fetchInfo = () => (loadInfo ? loadInfo() : api.levelUpInfo(campaignId));
  const reload = () =>
    fetchInfo()
      .then((i) => {
        setInfo(i);
        setLoadError(null);
        setPicks((p) => prunePicks(p, specsOf(i, resolving)));
      })
      .catch((e) => setLoadError(String((e as Error).message)));

  // The plan is fetched on open and again whenever the sheet changes under the dialog (a DM turn, a save).
  const sheetKey = JSON.stringify(character);
  useEffect(() => {
    let live = true;
    fetchInfo()
      .then((i) => {
        if (!live) return;
        setInfo(i);
        setLoadError(null);
        setPicks((p) => prunePicks(p, specsOf(i, resolving)));
      })
      .catch((e) => live && setLoadError(String((e as Error).message)));
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [campaignId, sheetKey]);

  const pending = resolving ? info?.pending[0] : undefined;
  const plan: LevelUpPlan | null = info?.plan ?? null;
  const targetLevel = resolving ? pending?.level ?? character.level : (plan?.level ?? character.level + 1);

  /** The specs for this run: the plan's choices, or the pending level's open ones. */
  const specs: Record<string, LevelUpSpec> = useMemo(() => {
    const src = resolving ? pending?.choices ?? {} : plan?.choices ?? {};
    return src;
  }, [resolving, pending, plan]);
  const hpSpec: LevelUpSpec | undefined = resolving ? specs.hp : plan?.hp;

  // Default the subclass to the only option.
  useEffect(() => {
    const sub = specs.subclass;
    if (sub?.options?.length === 1 && !picks.subclass) setPicks((p) => ({ ...p, subclass: sub.options![0].value }));
  }, [specs, picks.subclass]);

  // A guidebook subclass has none of the SRD subclass's own picks or features: they are hidden once one is picked.
  const libSubPicked = !!specs.subclass?.options?.find((o) => o.value === picks.subclass)?.dm_adjudicates;
  const hidden = (k: string) => libSubPicked && !!specs[k]?.srd_subclass;
  const genericKinds = Object.keys(specs).filter((k) => !NOT_GENERIC.has(k) && !hidden(k));
  const spellKinds = [...SPELL_KINDS, "swap", "cantrip_swap"].filter((k) => specs[k]);

  const steps = useMemo(() => {
    const s: { id: string; title: string }[] = [];
    if (!resolving) s.push({ id: "overview", title: "Overview" });
    if (hpSpec) s.push({ id: "hp", title: "Hit points" });
    if (specs.subclass) s.push({ id: "subclass", title: "Subclass" });
    if (genericKinds.length) s.push({ id: "choices", title: "Choices" });
    if (specs.invocation_swap) s.push({ id: "invswap", title: "Invocations" });
    if (specs.asi) s.push({ id: "asi", title: "Ability scores" });
    if (spellKinds.length) s.push({ id: "spells", title: "Spells" });
    s.push({ id: "confirm", title: "Confirm" });
    return s;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resolving, hpSpec, specs]);
  const cur = steps[Math.min(step, steps.length - 1)];
  const stepKey = steps.map((s) => s.id).join(",");
  useEffect(() => setStep(0), [stepKey]); // a reloaded plan with other steps starts again from the first

  const touch = (fn: (p: Picks) => Picks) => {
    setDirty(true);
    setRefusal(null);
    setPicks(fn);
  };
  const toggleKeep = (kind: string) =>
    touch((p) => ({
      ...p,
      keep: p.keep.includes(kind) ? p.keep.filter((k) => k !== kind) : [...p.keep, kind],
      ...(kind === "invocation_swap" ? { invDrop: "", invLearn: [] } : kind === "cantrip_swap" ? { cantDrop: "", cantLearn: [] } : { swapDrop: "", swapLearn: [] }),
    }));
  const setMulti = (kind: string, vals: string[]) => touch((p) => ({ ...p, multi: { ...p.multi, [kind]: vals } }));

  const tryClose = () => {
    if (busy) return;
    if (dirty && !confirm("Discard level-up?")) return;
    onClose();
  };
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && tryClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  // ---- what the current picks add up to ----
  const asiTotal = Object.values(picks.asi).reduce((a, b) => a + b, 0);
  const asiPoints = specs.asi?.points ?? 2;
  const countOf = (kind: string) => picks.multi[kind]?.length ?? 0;
  /** Whether a kind's picks are complete enough to move on. When resolving, anything may be left open. */
  const kindDone = (kind: string): boolean => {
    const spec = specs[kind];
    if (!spec) return true;
    const n = countOf(kind);
    const need = spec.count ?? 0;
    if (resolving) return n === 0 || !spec.exact || n === need;
    if ((spec.exact && spec.required !== false) || spec.required) return n === need;
    return n <= need;
  };
  const stepDone = (id: string): boolean => {
    switch (id) {
      case "subclass":
        return resolving || !!picks.subclass;      // a DM-granted level may leave the subclass open for later
      case "choices":
        return genericKinds.every(kindDone);
      case "asi":
        if (picks.useFeat) return !!picks.feat;
        return resolving ? asiTotal === 0 || asiTotal === asiPoints : asiTotal === asiPoints;
      case "invswap":
        return !!picks.invDrop === (picks.invLearn.length > 0);
      case "spells":
        return SPELL_KINDS.every(kindDone) && (!!picks.swapDrop === (picks.swapLearn.length > 0)) && (!!picks.cantDrop === (picks.cantLearn.length > 0));
      default:
        return true;
    }
  };
  const stepHint = (id: string): string => {
    if (id === "subclass") return "Choose a subclass";
    if (id === "invswap") return "Finish or clear the invocation swap";
    if (id === "asi" && picks.useFeat) return "Choose a feat";
    if (id === "asi") return `Spend ${asiPoints - asiTotal} more point${asiPoints - asiTotal === 1 ? "" : "s"}`;
    if (id === "spells" && !!picks.swapDrop !== picks.swapLearn.length > 0) return "Finish or clear the spell swap";
    if (id === "spells" && !!picks.cantDrop !== picks.cantLearn.length > 0) return "Finish or clear the cantrip swap";
    const bad = (id === "choices" ? genericKinds : SPELL_KINDS).find((k) => !kindDone(k));
    if (bad) return `Choose ${(specs[bad].count ?? 0) - countOf(bad)} more: ${specs[bad].label}`;
    return "";
  };

  const choicesBody = (): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    if (resolving) {
      if (hpSpec) out.hp = picks.hp; // keeping the average settles the open HP choice too
      if (pending) out.level = pending.level;
    } else {
      out.hp = picks.hp;
      if (plan) out.level = plan.level; // the server refuses if the sheet has moved on to another level
    }
    if (specs.subclass && picks.subclass) out.subclass = picks.subclass;
    if (picks.useFeat && picks.feat && specs.feat) out.feat = picks.feat;
    else if (asiTotal > 0) out.asi = Object.fromEntries(Object.entries(picks.asi).filter(([, v]) => v > 0));
    for (const [k, v] of Object.entries(picks.multi)) if (specs[k] && v.length && !hidden(k)) out[k] = v;
    if (specs.swap && picks.swapDrop && picks.swapLearn.length) out.swap = { drop: picks.swapDrop, learn: picks.swapLearn[0] };
    if (specs.invocation_swap && picks.invDrop && picks.invLearn.length) out.invocation_swap = { drop: picks.invDrop, learn: picks.invLearn[0] };
    if (specs.cantrip_swap && picks.cantDrop && picks.cantLearn.length) out.cantrip_swap = { drop: picks.cantDrop, learn: picks.cantLearn[0] };
    if (resolving) {
      for (const k of picks.keep) if (specs[k] && !(k in out)) out[k] = "keep";
      // nothing but optional swaps left unsettled: an untouched swap counts as kept, no box to tick
      const settled = Object.keys(specs).filter((k) => !SWAP_KINDS.includes(k)).every((k) => k in out);
      if (settled) for (const k of SWAP_KINDS) if (specs[k] && specs[k].defer_open && !(k in out)) out[k] = "keep";
    }
    return out;
  };
  const nothingToApply = resolving && Object.keys(choicesBody()).filter((k) => k !== "level").length === 0;

  const confirm_ = async () => {
    setBusy(true);
    setRefusal(null);
    try {
      const out = await onSubmit(mode, choicesBody());
      if (out.ok) onClose();
      else {
        setRefusal(out.text || "The level-up was refused.");
        void reload(); // the sheet may have moved on: show the plan as it is now
      }
    } catch (e) {
      setRefusal(String((e as Error).message));
      void reload();
    } finally {
      setBusy(false);
    }
  };

  const title = resolving ? `Finish level-up: ${character.name}, level ${targetLevel}` : `Level up: ${character.name} to level ${targetLevel}`;
  const ready = !!info && (resolving ? !!pending : !!plan);

  return (
    <div className="modal-backdrop" onMouseDown={tryClose}>
      <div className="modal wizard levelup" onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="link" onClick={tryClose} aria-label="Close">✕</button>
        </div>
        {note && <p className="muted small">{note}</p>}
        {loadError && <div className="error">{loadError}</div>}
        {!info && !loadError && <p className="muted">Loading…</p>}
        {info && !ready && (
          <p className="muted">{resolving ? "There is nothing left to finish." : "You are already at level 20."}</p>
        )}
        {ready && (
          <>
            <ol className="wizard-steps">
              {steps.map((s, i) => (
                <li key={s.id} className={s.id === cur.id ? "current" : i < step ? "done" : ""}>{s.title}</li>
              ))}
            </ol>
            <div className="wizard-body">
              {cur.id === "overview" && plan && <Overview plan={plan} character={character} hideSrdSubclass={libSubPicked} />}
              {cur.id === "hp" && hpSpec && (
                <HitPoints spec={hpSpec} character={character} resolving={resolving} pick={picks.hp} onPick={(hp) => touch((p) => ({ ...p, hp }))} level={targetLevel} />
              )}
              {cur.id === "subclass" && plan && (
                <Subclass spec={specs.subclass} plan={plan} selected={picks.subclass} onPick={(v) => touch((p) => ({ ...p, subclass: v }))} />
              )}
              {cur.id === "choices" && (
                <>
                  {genericKinds.map((k) => (
                    <section key={k} className="lu-sec">
                      <h4>{specs[k].label} <span className="lu-count">{countOf(k)} of {specs[k].count ?? 1} chosen</span></h4>
                      <OptionPicker options={specs[k].options ?? []} selected={picks.multi[k] ?? []} count={specs[k].count ?? 1} onChange={(v) => setMulti(k, v)} />
                    </section>
                  ))}
                </>
              )}
              {cur.id === "invswap" && specs.invocation_swap && (
                <InvocationSwap
                  spec={specs.invocation_swap}
                  drop={picks.invDrop}
                  learn={picks.invLearn}
                  setSwap={(drop, learn) => touch((p) => ({ ...p, invDrop: drop, invLearn: learn, keep: p.keep.filter((k) => k !== "invocation_swap") }))}
                  resolving={resolving}
                  kept={picks.keep.includes("invocation_swap")}
                  toggleKeep={() => toggleKeep("invocation_swap")}
                />
              )}
              {cur.id === "asi" && specs.asi && (
                <Asi spec={specs.asi} feat={specs.feat} character={character} picks={picks.asi} onChange={(a) => touch((p) => ({ ...p, asi: a }))}
                  useFeat={picks.useFeat} onUseFeat={(useFeat) => touch((p) => ({ ...p, useFeat, ...(useFeat ? { asi: {} } : { feat: "" }) }))}
                  feat_={picks.feat} onFeat={(feat) => touch((p) => ({ ...p, feat }))} />
              )}
              {cur.id === "spells" && (
                <SpellsStep
                  plan={plan}
                  specs={specs}
                  picks={picks}
                  setMulti={setMulti}
                  setSwap={(drop, learn) => touch((p) => ({ ...p, swapDrop: drop, swapLearn: learn, keep: p.keep.filter((k) => k !== "swap") }))}
                  setCantripSwap={(drop, learn) => touch((p) => ({ ...p, cantDrop: drop, cantLearn: learn, keep: p.keep.filter((k) => k !== "cantrip_swap") }))}
                  keptCantrip={picks.keep.includes("cantrip_swap")}
                  toggleKeepCantrip={() => toggleKeep("cantrip_swap")}
                  resolving={resolving}
                  keptSwap={picks.keep.includes("swap")}
                  toggleKeepSwap={() => toggleKeep("swap")}
                />
              )}
              {cur.id === "confirm" && (
                <Confirm plan={plan} specs={specs} picks={picks} character={character} resolving={resolving} hpSpec={hpSpec} nothing={nothingToApply} level={targetLevel} />
              )}
            </div>
            {refusal && <div className="error lu-refusal" role="alert">{refusal}</div>}
            <div className="form-actions">
              {step > 0 ? <button disabled={busy} onClick={() => { setRefusal(null); setStep(step - 1); }}>Back</button> : <button className="link" onClick={tryClose}>{resolving ? "Later" : "Cancel"}</button>}
              <span className="sp" />
              {cur.id !== "confirm" ? (
                <>
                  {!stepDone(cur.id) && <span className="muted small">{stepHint(cur.id)}</span>}
                  <button className="primary" disabled={!stepDone(cur.id)} onClick={() => setStep(step + 1)}>Next: {steps[step + 1]?.title}</button>
                </>
              ) : (
                <button className="primary" disabled={busy || locked || nothingToApply} onClick={confirm_} title={locked ? "Wait for the DM's turn to finish" : undefined}>
                  {busy ? "Applying…" : resolving ? "Apply choices" : "Confirm level-up"}
                </button>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/* ---------------- overview ---------------- */

function SlotBoxes({ before, after }: { before: LevelUpSlot[]; after: LevelUpSlot[] }) {
  const levels = [...new Set([...before, ...after].map((s) => s.level))].sort((a, b) => a - b);
  if (!levels.length) return null;
  return (
    <div className="slotrow">
      {levels.map((lv) => {
        const b = before.find((s) => s.level === lv);
        const a = after.find((s) => s.level === lv);
        const pact = (a ?? b)?.pact;
        const cls = !b ? "new" : a && a.max !== b.max ? "chg" : "";
        return (
          <div key={lv} className={`slotbox ${cls}`}>
            <small>{ordinal(lv).toUpperCase()}{pact ? " PACT" : ""}{!b ? " (NEW)" : ""}</small>
            {b && b.max !== (a?.max ?? 0) ? <>{b.max}<span className="arrow">{"→"}</span><b>{a?.max ?? 0}</b></> : <b>{a?.max ?? b?.max}</b>}
          </div>
        );
      })}
    </div>
  );
}

function Overview({ plan, character, hideSrdSubclass }: { plan: LevelUpPlan; character: Character; hideSrdSubclass?: boolean }) {
  const pb = plan.proficiency_bonus;
  const srdSub = plan.features.srd_subclass ?? [];
  const f = hideSrdSubclass ? { ...plan.features, added: plan.features.added.filter((x) => !srdSub.includes(x)) } : plan.features;
  const resChanges = plan.resources.after.filter((r) => {
    const b = plan.resources.before.find((x) => x.name === r.name);
    return !b || b.max !== r.max;
  });
  const gain = plan.hp.gain_average ?? 0;
  return (
    <>
      <div className="two">
        <div className="pick"><strong>Proficiency bonus</strong><span>{pb.before === pb.after ? `${signed(pb.after)}, no change at level ${plan.level}` : `${signed(pb.before)} → ${signed(pb.after)}`}</span></div>
        <div className="pick"><strong>Hit points</strong><span>Max HP {character.max_hp}, about +{gain} with the average (d{plan.hp.die})</span></div>
      </div>
      {(plan.slots.before.length > 0 || plan.slots.after.length > 0) && (
        <>
          <h4>Spell slots</h4>
          <SlotBoxes before={plan.slots.before} after={plan.slots.after} />
        </>
      )}
      {f.replaced.length > 0 && (
        <>
          <h4>Changed</h4>
          <ul className="fl">
            {f.replaced.map((r, i) => {
              const o = parseFeature(r.old);
              const n = parseFeature(r.new);
              return (
                <li key={i} className="chg">
                  <span className="tg">Changed</span><strong>{n.name}</strong>{" "}
                  {(o.value || n.value) && <span className="delta"><span className="muted">{o.value || "–"}</span><span className="arrow">{"→"}</span><b>{n.value || "–"}</b></span>}
                  {n.text && <p>{n.text}</p>}
                </li>
              );
            })}
          </ul>
        </>
      )}
      {f.added.length > 0 && (
        <>
          <h4>Gained</h4>
          <ul className="fl">
            {f.added.map((line, i) => {
              const n = parseFeature(line);
              return <li key={i}><span className="tg">New</span><strong>{n.name}</strong>{n.value && <span className="muted"> ({n.value})</span>}{n.text && <p>{n.text}</p>}</li>;
            })}
          </ul>
        </>
      )}
      {f.removed.length > 0 && (
        <>
          <h4>Removed</h4>
          <ul className="fl">
            {f.removed.map((line, i) => <li key={i} className="rem"><span className="tg">Removed</span><strong>{parseFeature(line).name}</strong></li>)}
          </ul>
        </>
      )}
      {f.added.length + f.replaced.length + f.removed.length === 0 && <p className="muted small">No class features change at this level.</p>}
      {resChanges.length > 0 && (
        <>
          <h4>Resources</h4>
          <ul className="trait-list">
            {resChanges.map((r) => {
              const b = plan.resources.before.find((x) => x.name === r.name);
              return <li key={r.name}>{r.name}: {b ? `${b.max} → ${r.max}` : `${r.max}`} ({r.recharge} rest)</li>;
            })}
          </ul>
        </>
      )}
    </>
  );
}

/* ---------------- hit points ---------------- */

function HitPoints({ spec, character, resolving, pick, onPick, level }: { spec: LevelUpSpec; character: Character; resolving: boolean; pick: "average" | "roll"; onPick: (p: "average" | "roll") => void; level: number }) {
  const die = spec.die ?? 8;
  const con = (spec.con_mod ?? 0) + (spec.bonus ?? 0);
  const avg = resolving ? spec.applied ?? spec.gain_average ?? 0 : spec.gain_average ?? 0;
  const lo = Math.max(1, 1 + con);
  const hi = Math.max(1, die + con);
  const diceBefore = character.hit_dice;
  return (
    <>
      {resolving && (
        <div className="hint">
          The DM raised you to level {level} and the average hit points (+{avg}) are already on your sheet. Keep them, or roll instead; a roll replaces the average, it is not added to it. Closing this window leaves the choice open.
        </div>
      )}
      <p className="muted small">
        Hit die <b>d{die}</b>, Constitution modifier <b>{signed(spec.con_mod ?? 0)}</b>{spec.bonus ? <>, plus <b>{signed(spec.bonus)}</b> from your race or class</> : null}. Hit points never go up by less than 1.
      </p>
      <div className="two">
        <button className={`opt ${pick === "average" ? "selected" : ""}`} onClick={() => onPick("average")}>
          <span>{resolving ? "Keep the average" : "Take the average"}</span>
          <span className="big">+{avg}</span>
          <span>{resolving ? "Already applied." : `(${die} / 2 + 1) ${signed(con)}. Always the same.`}</span>
        </button>
        <button className={`opt ${pick === "roll" ? "selected" : ""}`} onClick={() => onPick("roll")}>
          <span>{resolving ? "Roll instead" : "Roll the hit die"}</span>
          <span className="big">{spec.roll ?? `1d${die}`}</span>
          <span>{lo} to {hi} total. The app rolls it for you when you confirm, and the result stays; you can't re-roll.</span>
        </button>
      </div>
      <table className="tbl">
        <tbody>
          <tr><th>Max HP</th><td className="r">{character.max_hp}<span className="arrow">{"→"}</span><b>{pick === "average" ? `${resolving ? character.max_hp : character.max_hp + avg}` : `${character.max_hp + (resolving ? lo - avg : lo)} to ${character.max_hp + (resolving ? hi - avg : hi)}`}</b>{pick === "roll" && " (rolled at Confirm)"}</td></tr>
          {!resolving && <tr><th>Hit dice</th><td className="r">{diceBefore}<span className="arrow">{"→"}</span><b>{diceBefore.replace(/^\d+/, String(level))}</b></td></tr>}
        </tbody>
      </table>
    </>
  );
}

/* ---------------- subclass ---------------- */

function Subclass({ spec, plan, selected, onPick }: { spec: LevelUpSpec; plan: LevelUpPlan; selected: string; onPick: (v: string) => void }) {
  const srdSub = plan.features.srd_subclass ?? [];
  const libPicked = !!spec.options?.find((o) => o.value === selected)?.dm_adjudicates;
  const gained = plan.features.added.filter((x) => !(libPicked && srdSub.includes(x))).map(parseFeature);
  // The intro line reads "Arcane Tradition (School of Evocation): ..."; match it to an option loosely (names differ by prefix).
  const norm = (t: string) => t.toLowerCase().replace(/^(the|school of|path of the|path of|college of|circle of the|circle of|domain of|oath of)\s+/, "").trim();
  const chosen = gained.find((g) => g.value && spec.options?.some((o) => [o.value, o.label].some((t) => norm(t) === norm(g.value) || t === g.value)));
  const picked = spec.options?.find((o) => o.value === selected);
  const [src, setSrc] = useState("all");
  const sources = [...new Set((spec.options ?? []).map((o) => o.source).filter((x): x is string => !!x))].map((initials) => ({ initials }));
  const intro = picked?.dm_adjudicates ? "" : chosen?.text || picked?.summary || spec.options?.[0]?.summary || "";
  const rest = gained.filter((g) => g !== chosen);
  return (
    <>
      <p className="muted small">Choose your {chosen?.name ?? "subclass"}. You choose once, and it can't change later.</p>
      <SourceFilter sources={sources} value={src} onChange={setSrc} />
      <div className="pick-grid lu-one">
        {(spec.options ?? []).filter((o) => matchesSource(o.source, src)).map((o) => (
          <button key={o.value} className={`pick ${selected === o.value ? "selected" : ""}`} onClick={() => onPick(o.value)}>
            <div className="top"><strong>{o.label}</strong><SourceTag source={o.source} /></div>
            <span>{chosen?.name ?? "Subclass"}{o.summary ? ` · ${o.summary}` : ""}</span>
            {o.dm_adjudicates && <span><DmBadge /></span>}
          </button>
        ))}
      </div>
      {picked?.dm_adjudicates && <DmNotice />}
      {intro && !picked?.dm_adjudicates && <p className="sdesc">{intro}</p>}
      {rest.length > 0 && (
        <>
          <h4>You gain at level {plan.level}</h4>
          <ul className="fl">
            {rest.map((g, i) => <li key={i} className="sub-f"><strong>{g.name}</strong>{g.text && <p>{g.text}</p>}</li>)}
          </ul>
        </>
      )}
    </>
  );
}

/* ---------------- ability scores ---------------- */

function Asi({ spec, feat, character, picks, onChange, useFeat, onUseFeat, feat_, onFeat }: {
  spec: LevelUpSpec; feat?: LevelUpSpec; character: Character; picks: Record<string, number>; onChange: (a: Record<string, number>) => void;
  useFeat: boolean; onUseFeat: (v: boolean) => void; feat_: string; onFeat: (v: string) => void;
}) {
  const points = spec.points ?? 2;
  const used = Object.values(picks).reduce((a, b) => a + b, 0);
  const cast = CASTING[character.class.toLowerCase()];
  const level = character.level + 1;
  const bump = (ab: string, d: 1 | -1) => {
    const next = { ...picks, [ab]: Math.max(0, (picks[ab] ?? 0) + d) };
    if (!next[ab]) delete next[ab];
    onChange(next);
  };
  if (feat && useFeat) {
    return (
      <>
        <div className="two">
          <button className="opt" onClick={() => onUseFeat(false)}><span>Ability Score Improvement</span><span>+2 to one score or +1 to two</span></button>
          <button className="opt selected" aria-pressed><span>Take a feat instead</span><span>From your guidebooks</span></button>
        </div>
        <OptionPicker options={feat.options ?? []} selected={feat_ ? [feat_] : []} count={1} onChange={(v) => onFeat(v[0] ?? "")} />
        {(feat.options ?? []).find((o) => o.value === feat_)?.dm_adjudicates && <DmNotice />}
      </>
    );
  }
  return (
    <>
      {feat && (
        <div className="two">
          <button className="opt selected" aria-pressed><span>Ability Score Improvement</span><span>+2 to one score or +1 to two</span></button>
          <button className="opt" onClick={() => onUseFeat(true)}><span>Take a feat instead</span><span>A feat from your guidebooks; the DM rules on it</span></button>
        </div>
      )}
      <div className="pts">
        <span>Points left:</span>
        {Array.from({ length: points }).map((_, i) => <span key={i} className={`lu-pip ${i < points - used ? "on" : ""}`} />)}
        <span className="muted small">+2 to one score, or +1 to two. No score goes past {spec.max_score ?? 20}.</span>
      </div>
      <div className="asi">
        {ABILITIES.map((ab) => {
          const a = spec.abilities?.[ab];
          const score = a?.score ?? character.abilities[ab];
          const add = picks[ab] ?? 0;
          const room = a?.plus2 ? 2 : a?.plus1 ? 1 : 0;
          const after = score + add;
          const dm = mod(after) - mod(score);
          const fx: string[] = [`Mod ${signed(mod(score))}${dm ? ` → ${signed(mod(after))}` : ""}`];
          if (dm) {
            if (ab === "strength" || ab === "dexterity") fx.push(`attacks and damage with ${ab === "strength" ? "melee" : "ranged and finesse"} weapons ${signed(dm)}`);
            if (ab === "dexterity") fx.push("AC from light or medium armor may rise");
            if (ab === "constitution") fx.push(`max HP ${signed(dm)} per level (retroactive, about ${signed(dm * level)})`);
            if (ab === cast) fx.push(`spell save DC and spell attack ${signed(dm)}`);
          } else if (room === 0) fx.push("already at the maximum");
          else if (add === 0 && !a?.plus2) fx.push("only +1 is possible (max 20)");
          else if (add === 0 && mod(score) === mod(score + 1)) fx.push("+1 alone won't change the modifier");
          return (
            <div className="row-sel" key={ab}>
              <span className="nm">{ABBR[ab]}</span>
              <span className={`sc ${add ? "up" : ""}`}>{after}</span>
              <button disabled={add === 0} onClick={() => bump(ab, -1)} aria-label={`Lower ${ab}`}>{"−"}</button>
              <button disabled={used >= points || add >= room} onClick={() => bump(ab, 1)} aria-label={`Raise ${ab}`}>+</button>
              <span className="fx">{add ? <b>was {score}. </b> : null}{fx.join(" · ")}</span>
            </div>
          );
        })}
      </div>
      {!feat && <div className="hint">Feats are not part of the SRD, so this is ability scores only.</div>}
    </>
  );
}

/* ---------------- option pickers (class choices and spells) ---------------- */

function OptionPicker({ options, selected, count, onChange, taken }: { options: LevelUpOption[]; selected: string[]; count: number; onChange: (v: string[]) => void; taken?: Set<string> }) {
  const [q, setQ] = useState("");
  const [lvl, setLvl] = useState<number | "all">("all");
  const [src, setSrc] = useState("all");
  const sources = [...new Set(options.map((o) => o.source).filter((x): x is string => !!x))].map((initials) => ({ initials }));
  const levels = [...new Set(options.map((o) => o.level).filter((l): l is number => l !== undefined))].sort((a, b) => a - b);
  const query = q.trim().toLowerCase();
  const shown = options.filter(
    (o) => (lvl === "all" || o.level === lvl) && matchesSource(o.source, src) && (!query || o.label.toLowerCase().includes(query) || (o.summary ?? "").toLowerCase().includes(query)),
  );
  const toggle = (v: string) => {
    if (selected.includes(v)) onChange(selected.filter((x) => x !== v));
    else if (count === 1) onChange([v]);
    else if (selected.length < count) onChange([...selected, v]);
  };
  const groups: [number | undefined, LevelUpOption[]][] = levels.length
    ? levels.map((l) => [l, shown.filter((o) => o.level === l)] as [number, LevelUpOption[]]).filter(([, os]) => os.length)
    : [[undefined, shown]];
  const full = selected.length >= count && count > 1;
  return (
    <>
      <SourceFilter sources={sources} value={src} onChange={setSrc} />
      {(options.length > 8 || levels.length > 1) && (
        <div className="lu-filter">
          {options.length > 8 && <input type="search" placeholder="Search by name or effect" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search options" />}
          {levels.length > 1 && (
            <span className="lu-chips">
              <button className={`link ${lvl === "all" ? "active" : ""}`} onClick={() => setLvl("all")}>All</button>
              {levels.map((l) => <button key={l} className={`link ${lvl === l ? "active" : ""}`} onClick={() => setLvl(l)}>{l === 0 ? "Cantrips" : `${ordinal(l)} level`}</button>)}
            </span>
          )}
        </div>
      )}
      {groups.map(([l, os]) => (
        <div key={String(l)} className="lu-group">
          {l !== undefined && levels.length > 1 && <h5>{l === 0 ? "Cantrips" : `${ordinal(l)} level`}</h5>}
          <div className="sp-list">
            {os.map((o) => {
              const on = selected.includes(o.value);
              const blocked = !!taken?.has(o.value) || (!on && full);
              return (
                <button key={o.value} className={`spell ${on ? "selected" : ""} ${taken?.has(o.value) ? "known" : ""}`} disabled={blocked} aria-pressed={on} onClick={() => toggle(o.value)}>
                  <strong>{o.label} <SourceTag source={o.source} /> {o.dm_adjudicates && <DmBadge />}</strong>
                  {o.summary && <small>{taken?.has(o.value) ? "picked under another choice. " : ""}{o.summary}</small>}
                </button>
              );
            })}
          </div>
        </div>
      ))}
      {shown.length === 0 && <p className="muted small">Nothing matches.</p>}
    </>
  );
}

function SpellsStep({ plan, specs, picks, setMulti, setSwap, setCantripSwap, resolving, keptSwap, toggleKeepSwap, keptCantrip, toggleKeepCantrip }: { plan: LevelUpPlan | null; specs: Record<string, LevelUpSpec>; picks: Picks; setMulti: (k: string, v: string[]) => void; setSwap: (drop: string, learn: string[]) => void; setCantripSwap: (drop: string, learn: string[]) => void; resolving: boolean; keptSwap: boolean; toggleKeepSwap: () => void; keptCantrip: boolean; toggleKeepCantrip: () => void }) {
  const kinds = SPELL_KINDS.filter((k) => specs[k]);
  const takenFor = (kind: string) => {
    const t = new Set<string>();
    for (const [k, v] of Object.entries(picks.multi)) if (k !== kind) v.forEach((x) => t.add(x));
    if (kind !== "swap") picks.swapLearn.forEach((x) => t.add(x));
    if (kind !== "cantrip_swap") picks.cantLearn.forEach((x) => t.add(x));
    return t;
  };
  const prepared = specs.spells?.kind === "prepared";
  const heading = (k: string) => {
    const s = specs[k];
    const n = countOf(picks, k);
    if (k === "spells" && prepared) return `Prepared spells: up to ${s.count} more`;
    return `${s.label}: choose ${s.count}`.concat(` (${n} chosen)`);
  };
  return (
    <>
      {plan && (
        <div className="slotrow">
          <SlotBoxes before={plan.slots.before} after={plan.slots.after} />
          {prepared && specs.spells.prepared_count !== undefined && <div className="slotbox chg"><small>PREPARED</small><b>{specs.spells.prepared_count}</b></div>}
        </div>
      )}
      {kinds.map((k) => (
        <section key={k} className="lu-sec">
          <h4>{heading(k)}</h4>
          {k === "spells" && prepared && (
            <div className="hint">Your prepared count is now {specs.spells.prepared_count}. Pick up to {specs.spells.count} more now; picking fewer is fine, and you can change prepared spells after a long rest as always.</div>
          )}
          <OptionPicker options={specs[k].options ?? []} selected={picks.multi[k] ?? []} count={specs[k].count ?? 1} onChange={(v) => setMulti(k, v)} taken={takenFor(k)} />
        </section>
      ))}
      {specs.swap && (
        <section className="lu-sec">
          <h4>Replace a known spell <span className="lu-count">optional</span></h4>
          <label className="lu-swap">Spell to forget
            <select value={picks.swapDrop} onChange={(e) => setSwap(e.target.value, e.target.value ? picks.swapLearn : [])}>
              <option value="">Keep all my spells</option>
              {(specs.swap.drop ?? []).map((o) => <option key={o.value} value={o.value}>{o.label} ({ordinal(o.level ?? 1)})</option>)}
            </select>
          </label>
          {picks.swapDrop && (
            <>
              <div className="muted small">Learn instead:</div>
              <OptionPicker options={specs.swap.learn ?? []} selected={picks.swapLearn} count={1} onChange={(v) => setSwap(picks.swapDrop, v)} taken={takenFor("swap")} />
            </>
          )}
          {resolving && specs.swap.defer_open && (
            <label className="lu-swap"><input type="checkbox" checked={keptSwap} onChange={toggleKeepSwap} /> Keep my spells (close this swap)</label>
          )}
        </section>
      )}
      {specs.cantrip_swap && (
        <section className="lu-sec">
          <h4>Replace a cantrip <span className="lu-count">optional</span></h4>
          <div className="hint warn">{specs.cantrip_swap.note ?? "Optional rule (beyond SRD 5.1): your DM may not use it"}</div>
          <label className="lu-swap">Cantrip to forget
            <select value={picks.cantDrop} onChange={(e) => setCantripSwap(e.target.value, e.target.value ? picks.cantLearn : [])}>
              <option value="">Keep my cantrips</option>
              {(specs.cantrip_swap.drop ?? []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
          </label>
          {picks.cantDrop && (
            <>
              <div className="muted small">Learn instead:</div>
              <OptionPicker options={specs.cantrip_swap.learn ?? []} selected={picks.cantLearn} count={1} onChange={(v) => setCantripSwap(picks.cantDrop, v)} taken={takenFor("cantrip_swap")} />
            </>
          )}
          {resolving && specs.cantrip_swap.defer_open && (
            <label className="lu-swap"><input type="checkbox" checked={keptCantrip} onChange={toggleKeepCantrip} /> Keep my cantrips (close this swap)</label>
          )}
        </section>
      )}
    </>
  );
}

/** Warlock: replace one known Eldritch Invocation with another legal at this level (SRD 5.1), or keep them all. */
function InvocationSwap({ spec, drop, learn, setSwap, resolving, kept, toggleKeep }: { spec: LevelUpSpec; drop: string; learn: string[]; setSwap: (drop: string, learn: string[]) => void; resolving: boolean; kept: boolean; toggleKeep: () => void }) {
  return (
    <section className="lu-sec">
      <h4>Replace an invocation <span className="lu-count">optional</span></h4>
      <div className="hint">When you gain a level you can swap one invocation you know for another you could learn at this level.</div>
      <label className="lu-swap">Invocation to replace
        <select value={drop} onChange={(e) => setSwap(e.target.value, e.target.value ? learn : [])}>
          <option value="">Keep my invocations</option>
          {(spec.drop ?? []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </label>
      {drop && (
        <>
          <div className="muted small">Learn instead:</div>
          <OptionPicker options={spec.learn ?? []} selected={learn} count={1} onChange={(v) => setSwap(drop, v)} />
        </>
      )}
      {resolving && (
        <label className="lu-swap"><input type="checkbox" checked={kept} onChange={toggleKeep} /> Keep my invocations (close this swap)</label>
      )}
    </section>
  );
}
const countOf = (picks: Picks, k: string) => picks.multi[k]?.length ?? 0;

/* ---------------- confirm ---------------- */

function Confirm({ plan, specs, picks, character, resolving, hpSpec, nothing, level }: { plan: LevelUpPlan | null; specs: Record<string, LevelUpSpec>; picks: Picks; character: Character; resolving: boolean; hpSpec?: LevelUpSpec; nothing: boolean; level: number }) {
  const label = (kind: string, v: string) => (specs[kind]?.options ?? []).find((o) => o.value === v)?.label ?? v;
  const asi = Object.entries(picks.asi).filter(([, v]) => v > 0);
  const avg = resolving ? hpSpec?.applied ?? 0 : hpSpec?.gain_average ?? 0;
  const rows: [string, string][] = [];
  if (!resolving) rows.push(["Level", `${character.level} → ${level}`]);
  if (hpSpec) {
    rows.push([
      "Hit points",
      picks.hp === "roll"
        ? `${resolving ? "Roll instead of the +" + avg + " average" : "Roll"} ${hpSpec.roll ?? ""}: rolled at Confirm`
        : resolving ? `Keep the average (+${avg})` : `Average: +${avg} (max HP ${character.max_hp} → ${character.max_hp + avg})`,
    ]);
  }
  if (plan && !resolving) rows.push(["Proficiency bonus", plan.proficiency_bonus.before === plan.proficiency_bonus.after ? `${signed(plan.proficiency_bonus.after)} (no change)` : `${signed(plan.proficiency_bonus.before)} → ${signed(plan.proficiency_bonus.after)}`]);
  if (specs.subclass && picks.subclass) rows.push(["Subclass", picks.subclass + (specs.subclass.options?.find((o) => o.value === picks.subclass)?.dm_adjudicates ? " (DM adjudicates)" : "")]);
  if (picks.useFeat && picks.feat) rows.push(["Feat", picks.feat + " (DM adjudicates)"]);
  if (asi.length) rows.push(["Ability scores", asi.map(([ab, v]) => `${ABBR[ab]} ${character.abilities[ab as keyof Character["abilities"]]} → ${character.abilities[ab as keyof Character["abilities"]] + v}`).join(", ")]);
  for (const k of Object.keys(specs)) {
    if (specs[k].srd_subclass && specs.subclass?.options?.find((o) => o.value === picks.subclass)?.dm_adjudicates) continue;
    if (k === "hp" || k === "subclass" || k === "asi" || k === "feat" || k === "swap" || k === "cantrip_swap" || k === "invocation_swap") continue;
    const v = picks.multi[k] ?? [];
    if (v.length) rows.push([specs[k].label, v.map((x) => label(k, x)).join(", ")]);
    else if (resolving) rows.push([specs[k].label, "left open for later"]);
  }
  if (specs.swap && picks.swapDrop && picks.swapLearn[0]) {
    const drop = specs.swap.drop?.find((o) => o.value === picks.swapDrop)?.label ?? picks.swapDrop;
    const learn = specs.swap.learn?.find((o) => o.value === picks.swapLearn[0])?.label ?? picks.swapLearn[0];
    rows.push(["Spell swap", `${drop} → ${learn}`]);
  }
  if (specs.cantrip_swap && picks.cantDrop && picks.cantLearn[0]) {
    const drop = specs.cantrip_swap.drop?.find((o) => o.value === picks.cantDrop)?.label ?? picks.cantDrop;
    const learn = specs.cantrip_swap.learn?.find((o) => o.value === picks.cantLearn[0])?.label ?? picks.cantLearn[0];
    rows.push(["Cantrip swap (optional rule, beyond SRD 5.1)", `${drop} → ${learn}`]);
  }
  if (specs.invocation_swap && picks.invDrop && picks.invLearn[0]) rows.push(["Invocation swap", `${picks.invDrop} → ${picks.invLearn[0]}`]);
  for (const k of picks.keep) if (specs[k]) rows.push([specs[k].label, "keep as it is (closed)"]);
  return (
    <>
      <table className="tbl">
        <tbody>{rows.map(([k, v]) => <tr key={k}><th>{k}</th><td>{v}</td></tr>)}</tbody>
      </table>
      {plan && !resolving && <SlotBoxes before={plan.slots.before} after={plan.slots.after} />}
      {nothing && <div className="hint warn">You haven't chosen anything yet. Go back to pick something, or press Later to leave it for another time.</div>}
      <div className="hint">Nothing has been applied yet. Confirm {resolving ? "settles these choices on your sheet" : "adds this to your sheet"}, adds a line to the story (Rewind undoes it) and tells the DM what you gained.</div>
    </>
  );
}
