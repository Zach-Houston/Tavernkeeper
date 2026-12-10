import { useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "../api";
import type { Character, CreationData, GuidebookOption, SrdClass, SrdRace, SrdSpell } from "../types";
import { DmBadge, DmNotice, LibraryPick, SourceFilter, SourceTag, matchesSource, useGuidebook } from "./GuidebookOptions";

type Method = "standard" | "pointbuy" | "roll";
const STEPS = ["Race", "Class", "Abilities", "Skills", "Spells", "Details", "Backstory", "Review"] as const;
type Step = (typeof STEPS)[number];
/** Keeping the hero a story was written for: only the name, alignment and backstory can change. */
const KEEP_STEPS: Step[] = ["Details", "Backstory", "Review"];
const MAX_BACKSTORY = 2000;

const mod = (n: number) => Math.floor((n - 10) / 2);
const fmt = (n: number) => (n >= 0 ? `+${n}` : `${n}`);
const title = (s: string) => s.replace(/\b\w/g, (c) => c.toUpperCase());
const ABBR = (a: string) => a.slice(0, 3).toUpperCase();

function roll4d6(): number {
  const dice = Array.from({ length: 4 }, () => 1 + (crypto.getRandomValues(new Uint32Array(1))[0] % 6));
  return dice.sort((a, b) => b - a).slice(0, 3).reduce((s, d) => s + d, 0);
}

interface Props {
  onClose: () => void;
  onDone: (c: Character) => Promise<void>;
  /** A story written around its own hero: the wizard offers to keep, change or replace them. */
  heroTemplate?: { name: string; hero: Character };
  /** What the new character is for (the campaign's or adventure's premise), shown to "Suggest one". */
  premise?: string;
  doneLabel?: string;
}

export function CharacterWizard({ onClose, onDone, heroTemplate, premise = "", doneLabel = "Use this character" }: Props) {
  const [data, setData] = useState<CreationData | null>(null);
  const [step, setStep] = useState<Step>("Race");
  const [intro, setIntro] = useState(!!heroTemplate);   // the "hero this story was written for" screen
  const [keep, setKeep] = useState(false);               // keep that hero as written
  const [suggesting, setSuggesting] = useState(false);
  const [suggestion, setSuggestion] = useState<string | null>(null);
  const [suggestError, setSuggestError] = useState<string | null>(null);
  const [srdRace, setSrdRace] = useState<SrdRace | null>(null);
  // a race from a guidebook: the app models none of it, so the player picks the ability increases and the speed
  const [libRace, setLibRace] = useState<GuidebookOption | null>(null);
  const [libMode, setLibMode] = useState<"21" | "111">("21");
  const [libPlus2, setLibPlus2] = useState("");
  const [libPlus1, setLibPlus1] = useState("");
  const [libTriple, setLibTriple] = useState<string[]>([]);
  const [libSpeed, setLibSpeed] = useState(30);
  const [libCantrips, setLibCantrips] = useState<number[]>([]);
  const [libSpells, setLibSpells] = useState<number[]>([]);
  const [libSub, setLibSub] = useState<GuidebookOption | null>(null);   // a class that picks its subclass at level 1
  const [source, setSource] = useState("all");
  const [cls, setCls] = useState<SrdClass | null>(null);
  const [method, setMethod] = useState<Method>("standard");
  const [scores, setScores] = useState<Record<string, number | null>>({});
  const [rolled, setRolled] = useState<number[]>([]);
  const [bonusChoices, setBonusChoices] = useState<string[]>([]);
  const [skills, setSkills] = useState<string[]>([]);
  const [extraSkills, setExtraSkills] = useState<string[]>([]);
  const [bgSkills, setBgSkills] = useState<string[]>([]);
  const [expertise, setExpertise] = useState<string[]>([]);
  const [background, setBackground] = useState("");
  const [style, setStyle] = useState("");
  const [ancestry, setAncestry] = useState("");
  const [raceCantrip, setRaceCantrip] = useState("");
  const [cantrips, setCantrips] = useState<string[]>([]);
  const [spellPicks, setSpellPicks] = useState<string[]>([]);
  const [language, setLanguage] = useState("");
  const [favoredEnemy, setFavoredEnemy] = useState("");
  const [favoredTerrain, setFavoredTerrain] = useState("");
  const [name, setName] = useState("");
  const [alignment, setAlignment] = useState("");
  const [backstory, setBackstory] = useState("");
  const [preview, setPreview] = useState<Character | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api.creationData().then(setData).catch((e) => setError(String(e.message)));
  }, []);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const guide = useGuidebook([{ kind: "race" }, { kind: "subclass" }, { kind: "spell", params: { max_level: 1 } }]);
  const libSubs = (guide.options.subclass ?? []).filter((o) => o.class === cls?.id);   // only for cleric, sorcerer and warlock
  const libBonuses: Record<string, number> = useMemo(
    () => (libMode === "21" ? (libPlus2 && libPlus1 && libPlus2 !== libPlus1 ? { [libPlus2]: 2, [libPlus1]: 1 } : {}) : Object.fromEntries(libTriple.map((a) => [a, 1]))),
    [libMode, libPlus2, libPlus1, libTriple],
  );
  const race: SrdRace | null = useMemo(
    () => (libRace ? { id: "library", name: libRace.name, race: libRace.name, bonuses: libBonuses, speed: libSpeed, size: "Medium", languages: ["Common"], extra_languages: 1, traits: [] } : srdRace),
    [libRace, libBonuses, libSpeed, srdRace],
  );
  const abilities = data?.abilities ?? [];
  const finalScores = useMemo(() => {
    const out: Record<string, number> = {};
    for (const a of abilities) {
      out[a] = (scores[a] ?? 0) + (race?.bonuses[a] ?? 0) + (bonusChoices.includes(a) ? 1 : 0);
    }
    return out;
  }, [abilities, scores, race, bonusChoices]);

  const casting = cls?.spellcasting;
  const preparedCount = casting ? Math.max(1, mod(finalScores[casting.ability] ?? 10) + 1) : 0;
  const spellTarget = casting ? (casting.spellbook ?? (casting.prepared ? preparedCount : casting.known ?? 0)) : 0;
  const hasSpellStep = !!casting || !!race?.bonus_cantrip;
  const steps: readonly Step[] = keep ? KEEP_STEPS : STEPS.filter((s) => s !== "Spells" || hasSpellStep);

  if (!data) {
    return (
      <Shell onClose={onClose} title="Create a character">
        {error ? <div className="error-banner">{error}</div> : <p className="muted">Loading the rules…</p>}
      </Shell>
    );
  }

  // --- the hero a story was written for ---
  const hero = heroTemplate?.hero;
  const keepHero = () => {
    if (!hero) return;
    setName(hero.name); setAlignment(hero.alignment ?? ""); setBackstory(hero.backstory ?? "");
    setKeep(true); setIntro(false); setStep("Details");
  };
  const scratch = () => { setKeep(false); setIntro(false); setStep("Race"); };
  /** Open the full wizard with the written hero's choices filled in as far as they can be read back from the sheet. */
  const changeHero = () => {
    if (!hero) return;
    const r = data.races.find((x) => x.name.toLowerCase() === hero.race.toLowerCase()) ?? data.races.find((x) => x.race?.toLowerCase() === hero.race.toLowerCase()) ?? null;
    const c = data.classes.find((x) => x.name.toLowerCase() === hero.class.toLowerCase()) ?? null;
    setKeep(false); setIntro(false); setStep("Race");
    setName(hero.name); setAlignment(hero.alignment ?? ""); setBackstory(hero.backstory ?? ""); setBackground(hero.background ?? "");
    setSrdRace(r); setCls(c);
    if (r && !r.choose_bonuses) {
      const base = Object.fromEntries(data.abilities.map((a) => [a, (hero.abilities[a as keyof typeof hero.abilities] ?? 8) - (r.bonuses[a] ?? 0)]));
      const cost = Object.values(base).reduce((s, v) => s + (data.point_buy.costs[String(v)] ?? 99), 0);
      if (cost <= data.point_buy.budget) { setMethod("pointbuy"); setScores(base); }
    }
    if (c) {
      const have = hero.skill_proficiencies ?? [];
      const allowed = c.skills === "any" ? Object.keys(data.skills) : c.skills;
      const picked = have.filter((s) => allowed.includes(s)).slice(0, c.skill_count);
      setSkills(picked);
      setBgSkills(have.filter((s) => !picked.includes(s) && !(r?.skills ?? []).includes(s)).slice(0, 2));
      if (c.fighting_styles) {
        const key = Object.keys(c.fighting_styles).find((k) => (hero.features ?? []).some((f) => f.toLowerCase().startsWith(`fighting style (${c.fighting_styles![k].replace(/^Fighting Style \(([^)]+)\).*/, "$1").toLowerCase()})`)));
        if (key) setStyle(key);
      }
    }
  };

  const suggest = async () => {
    setSuggesting(true); setSuggestError(null);
    try {
      const { backstory: text } = await api.suggestBackstory({
        race: keep ? hero?.race ?? "" : race?.name ?? "", class: keep ? hero?.class ?? "" : cls?.name ?? "",
        background: keep ? hero?.background ?? "" : background, name, alignment, premise, current: backstory,
      });
      if (backstory.trim()) setSuggestion(text); else setBackstory(text.slice(0, MAX_BACKSTORY));
    } catch (e) {
      setSuggestError(`${(e as Error).message}. You can still write the backstory yourself.`);
    } finally {
      setSuggesting(false);
    }
  };

  if (intro && hero) {
    return (
      <Shell onClose={onClose} title="Create your character">
        <div className="wizard-body">
          <div className="hero-banner">
            <strong>The hero this story was written for</strong>
            <div>{hero.name}, level {hero.level} {hero.race} {hero.class}{hero.background && ` (${hero.background})`}</div>
            {hero.backstory && <p className="backstory">{hero.backstory}</p>}
          </div>
          <p className="muted small">
            {heroTemplate!.name} is written around {hero.name}. Keep them, change anything, or build your own hero from scratch: the story is adjusted to match.
          </p>
        </div>
        <div className="form-actions">
          <button onClick={onClose}>Cancel</button>
          <button onClick={scratch}>Start from scratch</button>
          <button onClick={changeHero}>Change anything</button>
          <button className="primary" onClick={keepHero}>Keep {hero.name}</button>
        </div>
      </Shell>
    );
  }

  // --- ability helpers ---
  const pool = method === "standard" ? data.standard_array : method === "roll" ? rolled : [];
  const used = (v: number, except: string) => {
    const counts = new Map<number, number>();
    pool.forEach((p) => counts.set(p, (counts.get(p) ?? 0) + 1));
    abilities.forEach((a) => {
      if (a !== except && scores[a] != null) counts.set(scores[a]!, (counts.get(scores[a]!) ?? 0) - 1);
    });
    return (counts.get(v) ?? 0) <= 0;
  };
  const pointCost = abilities.reduce((s, a) => s + (data.point_buy.costs[String(scores[a] ?? 8)] ?? 0), 0);
  const setMethodAndReset = (m: Method) => {
    setMethod(m);
    setScores(m === "pointbuy" ? Object.fromEntries(abilities.map((a) => [a, 8])) : {});
    if (m === "roll") setRolled(Array.from({ length: 6 }, roll4d6).sort((a, b) => b - a));
  };
  const autoAssign = () => {
    const values = [...pool].sort((a, b) => b - a);
    const order = [...(cls?.primary ?? []), "dexterity", "constitution", "wisdom", "strength", "charisma", "intelligence"];
    const unique = order.filter((a, i) => order.indexOf(a) === i);
    setScores(Object.fromEntries(unique.map((a, i) => [a, values[i] ?? null])));
  };

  // --- validation per step ---
  const skillChoices: string[] = cls ? (cls.skills === "any" ? Object.keys(data.skills) : cls.skills) : [];
  const raceSkills = race?.skills ?? [];
  const taken = new Set([...raceSkills, ...skills, ...extraSkills, ...bgSkills]);
  const proficient = [...taken];
  const stepError = (s: Step): string | null => {
    if (s === "Race") return race ? (race.ancestry && !ancestry ? "Choose your draconic ancestry" : null) : "Choose a race";
    if (s === "Class") return cls ? (cls.fighting_styles && !style ? "Choose a fighting style" : null) : "Choose a class";
    if (s === "Abilities") {
      if (abilities.some((a) => scores[a] == null)) return "Assign a score to every ability";
      if (method === "pointbuy" && pointCost > data.point_buy.budget) return `Over budget: ${pointCost}/${data.point_buy.budget} points`;
      if (race?.choose_bonuses && bonusChoices.length !== race.choose_bonuses) return `Choose ${race.choose_bonuses} abilities for +1`;
      if (libRace && Object.keys(libBonuses).length !== (libMode === "21" ? 2 : 3)) return libMode === "21" ? "Choose the +2 and the +1 ability for your race" : "Choose three abilities for +1";
      return null;
    }
    if (s === "Skills") {
      if (skills.length !== (cls?.skill_count ?? 0)) return `Choose ${cls?.skill_count} class skills`;
      if (extraSkills.length !== (race?.extra_skills ?? 0)) return `Choose ${race?.extra_skills} extra skills`;
      if (bgSkills.length !== 2) return "Choose 2 background skills";
      if (expertise.length !== (cls?.expertise ?? 0)) return `Choose ${cls?.expertise} skills for Expertise`;
      return null;
    }
    if (s === "Spells") {
      if (race?.bonus_cantrip && !raceCantrip) return "Choose your racial cantrip";
      if (casting && cantrips.length + libCantrips.length !== casting.cantrips) return `Choose ${casting.cantrips} cantrips`;
      if (casting && spellPicks.length + libSpells.length !== spellTarget) return `Choose ${spellTarget} 1st-level spells`;
      return null;
    }
    if (s === "Details") return name.trim() ? null : "Give your character a name";
    return null;
  };

  const choices = () => ({
    name, race: libRace ? "library" : race?.id, class: cls?.id, ability_method: method,
    ...(libRace ? { library_race: libRace.id, library_bonuses: libBonuses, library_speed: libSpeed } : {}),
    ...(libSub && cls?.subclass_level === 1 ? { library_subclass: libSub.id } : {}),
    library_spells: [...libCantrips, ...libSpells],
    abilities: Object.fromEntries(abilities.map((a) => [a, scores[a] ?? 0])),
    bonus_choices: bonusChoices, skills, extra_skills: extraSkills, background, background_skills: bgSkills,
    expertise, fighting_style: style, ancestry, race_cantrip: raceCantrip, cantrips, spells: spellPicks,
    languages: language ? [language] : [], favored_enemy: favoredEnemy, favored_terrain: favoredTerrain,
    alignment, backstory,
  });

  const go = async (next: Step) => {
    setError(null);
    if (next === "Review" && keep && hero) {
      setPreview({ ...hero, name: name.trim(), alignment, backstory: backstory.trim() });
    } else if (next === "Review") {
      try {
        setPreview(await api.buildCharacter(choices()));
      } catch (e) {
        setError(String((e as Error).message));
        return;
      }
    }
    setStep(next);
  };
  const idx = steps.indexOf(step);
  const blocker = stepError(step);

  const toggle = <T,>(list: T[], set: (v: T[]) => void, v: T, max: number) =>
    set(list.includes(v) ? list.filter((x) => x !== v) : list.length < max ? [...list, v] : list);

  const spellList = (level: number, list: string): SrdSpell[] =>
    data.spells.filter((s) => s.level === level && s.classes.includes(list));

  return (
    <Shell onClose={onClose} title="Create a character">
      <ol className="wizard-steps">
        {steps.map((s, i) => (
          <li key={s} className={s === step ? "current" : i < idx ? "done" : ""}>{s}</li>
        ))}
      </ol>

      <div className="wizard-body">
        {step === "Race" && (
          <>
            <SourceFilter sources={guide.sources} value={source} onChange={setSource} />
            <div className="pick-grid">
              {matchesSource(undefined, source) && data.races.map((r) => (
                <button key={r.id} className={`pick ${!libRace && srdRace?.id === r.id ? "selected" : ""}`} onClick={() => { setSrdRace(r); setLibRace(null); setBonusChoices([]); setExtraSkills([]); setRaceCantrip(""); }}>
                  <strong>{r.name}</strong>
                  <span>
                    {Object.entries(r.bonuses).map(([a, v]) => `${ABBR(a)} +${v}`).join(", ")}
                    {r.choose_bonuses ? `, +1 to ${r.choose_bonuses} more` : ""} · speed {r.speed}
                  </span>
                </button>
              ))}
            </div>
            {(guide.options.race ?? []).length > 0 && source !== "core" && (
              <>
                <h4>From your guidebooks</h4>
                <div className="pick-grid">
                  {guide.options.race.filter((o) => matchesSource(o.source, source)).map((o) => (
                    <LibraryPick key={o.id} option={o} selected={libRace?.id === o.id}
                      onPick={() => { setLibRace(o); setSrdRace(null); setBonusChoices([]); setExtraSkills([]); setRaceCantrip(""); setAncestry(""); }} />
                  ))}
                </div>
              </>
            )}
            {libRace && (
              <>
                <DmNotice />
                <label>Speed (ft.)<input type="number" min={15} max={60} step={5} value={libSpeed} onChange={(e) => setLibSpeed(Number(e.target.value) || 30)} /></label>
                <small className="muted">A guidebook race gets size Medium, the speed above (editable) and one extra language; the app records the race and the ability increases you pick on the Abilities step, and the DM adjudicates the rest of its traits.</small>
              </>
            )}
            {race && !libRace && (
              <ul className="trait-list">{race.traits.map((t) => <li key={t}>{t}</li>)}</ul>
            )}
            {race?.ancestry && (
              <label>Draconic ancestry
                <select value={ancestry} onChange={(e) => setAncestry(e.target.value)}>
                  <option value="">Choose a dragon…</option>
                  {Object.entries(data.ancestries).map(([d, t]) => <option key={d} value={d}>{d} ({t})</option>)}
                </select>
              </label>
            )}
          </>
        )}

        {step === "Class" && (
          <>
            <div className="pick-grid">
              {data.classes.map((c) => (
                <button key={c.id} className={`pick ${cls?.id === c.id ? "selected" : ""}`} onClick={() => { setCls(c); setSkills([]); setExpertise([]); setStyle(""); setCantrips([]); setSpellPicks([]); setLibCantrips([]); setLibSpells([]); setLibSub(null); }}>
                  <strong>{c.name}</strong>
                  <span>d{c.hit_die} hit die · {c.primary.map(ABBR).join(", ")}{c.spellcasting ? " · spells" : ""}</span>
                </button>
              ))}
            </div>
            {cls && <ul className="trait-list">{cls.features.map((f) => <li key={f}>{f}</li>)}</ul>}
            {cls?.subclass_level === 1 && libSubs.length > 0 && (
              <>
                <h4>{cls.name} subclass: from your guidebooks</h4>
                <p className="muted small">The class lines above are the SRD subclass. Pick one of yours to replace it: the sheet names it and the DM rules on its features.</p>
                <div className="pick-grid">
                  {libSubs.map((o) => <LibraryPick key={o.id} option={o} selected={libSub?.id === o.id} onPick={() => setLibSub(libSub?.id === o.id ? null : o)} />)}
                </div>
                {libSub && <DmNotice />}
              </>
            )}
            {cls?.fighting_styles && (
              <label>Fighting style
                <select value={style} onChange={(e) => setStyle(e.target.value)}>
                  <option value="">Choose a style…</option>
                  {Object.entries(cls.fighting_styles).map(([k, t]) => <option key={k} value={k}>{t.replace(/^Fighting Style \(([^)]+)\).*/, "$1")}</option>)}
                </select>
                {style && <small className="muted">{cls.fighting_styles[style]}</small>}
              </label>
            )}
            {cls?.id === "ranger" && (
              <div className="grid2">
                <label>Favored enemy<input value={favoredEnemy} placeholder="e.g. undead" onChange={(e) => setFavoredEnemy(e.target.value)} /></label>
                <label>Favored terrain<input value={favoredTerrain} placeholder="e.g. forest" onChange={(e) => setFavoredTerrain(e.target.value)} /></label>
              </div>
            )}
          </>
        )}

        {step === "Abilities" && (
          <>
            <div className="method-tabs">
              {(["standard", "pointbuy", "roll"] as Method[]).map((m) => (
                <button key={m} className={method === m ? "active" : ""} onClick={() => setMethodAndReset(m)}>
                  {m === "standard" ? "Standard array" : m === "pointbuy" ? "Point buy" : "Roll 4d6"}
                </button>
              ))}
            </div>
            {method === "pointbuy" ? (
              <p className="muted small">Spend up to {data.point_buy.budget} points; scores run from 8 to 15. Spent: {pointCost}.</p>
            ) : (
              <p className="muted small">
                Assign {pool.join(", ") || "your rolls"} to your abilities.{" "}
                <button className="link" onClick={autoAssign} disabled={!pool.length}>Suggest for {cls?.name ?? "my class"}</button>
                {method === "roll" && <button className="link" onClick={() => setMethodAndReset("roll")}>Reroll</button>}
              </p>
            )}
            {libRace && (
              <div className="lib-bonus">
                <div className="method-tabs" role="group" aria-label={`${libRace.name} ability increases`}>
                  <button type="button" className={libMode === "21" ? "active" : ""} onClick={() => setLibMode("21")}>+2 and +1</button>
                  <button type="button" className={libMode === "111" ? "active" : ""} onClick={() => setLibMode("111")}>+1, +1 and +1</button>
                </div>
                {libMode === "21" ? (
                  <div className="grid2">
                    <label>+2 to<select value={libPlus2} onChange={(e) => setLibPlus2(e.target.value)}><option value="">Choose…</option>{abilities.filter((a) => a !== libPlus1).map((a) => <option key={a} value={a}>{title(a)}</option>)}</select></label>
                    <label>+1 to<select value={libPlus1} onChange={(e) => setLibPlus1(e.target.value)}><option value="">Choose…</option>{abilities.filter((a) => a !== libPlus2).map((a) => <option key={a} value={a}>{title(a)}</option>)}</select></label>
                  </div>
                ) : (
                  <div className="checks">
                    {abilities.map((a) => (
                      <label key={a} className="check"><input type="checkbox" checked={libTriple.includes(a)} onChange={() => toggle(libTriple, setLibTriple, a, 3)} />{title(a)}</label>
                    ))}
                  </div>
                )}
                <small className="muted">Your {libRace.name} ability increases (<SourceTag source={libRace.source} /> <DmBadge />): the app applies the ones you pick here.</small>
              </div>
            )}
            <div className="ability-assign">
              {abilities.map((a) => (
                <div key={a} className="ability-row">
                  <span className="abbr">{ABBR(a)}</span>
                  {method === "pointbuy" ? (
                    <span className="stepper">
                      <button onClick={() => setScores({ ...scores, [a]: Math.max(8, (scores[a] ?? 8) - 1) })}>−</button>
                      <span>{scores[a] ?? 8}</span>
                      <button onClick={() => setScores({ ...scores, [a]: Math.min(15, (scores[a] ?? 8) + 1) })}>+</button>
                    </span>
                  ) : (
                    <select value={scores[a] ?? ""} onChange={(e) => setScores({ ...scores, [a]: e.target.value ? Number(e.target.value) : null })}>
                      <option value="">—</option>
                      {[...new Set(pool)].sort((x, y) => y - x).map((v) => (
                        <option key={v} value={v} disabled={used(v, a) && scores[a] !== v}>{v}</option>
                      ))}
                    </select>
                  )}
                  <span className="bonus">
                    {(race?.bonuses[a] ?? 0) + (bonusChoices.includes(a) ? 1 : 0) ? `+${(race?.bonuses[a] ?? 0) + (bonusChoices.includes(a) ? 1 : 0)}` : ""}
                  </span>
                  <span className="final">{scores[a] != null ? `${finalScores[a]} (${fmt(mod(finalScores[a]))})` : ""}</span>
                  {race?.choose_bonuses && a !== "charisma" && (
                    <label className="check small">
                      <input type="checkbox" checked={bonusChoices.includes(a)}
                        onChange={() => toggle(bonusChoices, setBonusChoices, a, race.choose_bonuses ?? 0)} />+1
                    </label>
                  )}
                </div>
              ))}
            </div>
          </>
        )}

        {step === "Skills" && cls && (
          <>
            <h4>{cls.name} skills · choose {cls.skill_count}</h4>
            <div className="checks">
              {skillChoices.map((s) => (
                <label key={s} className="check">
                  <input type="checkbox" checked={skills.includes(s) || raceSkills.includes(s)}
                    disabled={raceSkills.includes(s) || (!skills.includes(s) && taken.has(s))}
                    onChange={() => toggle(skills, setSkills, s, cls.skill_count)} />
                  {title(s)} <small className="muted">{ABBR(data.skills[s])}</small>
                </label>
              ))}
            </div>
            {!!race?.extra_skills && (
              <>
                <h4>{race.name} Skill Versatility · choose {race.extra_skills}</h4>
                <div className="checks">
                  {Object.keys(data.skills).map((s) => (
                    <label key={s} className="check">
                      <input type="checkbox" checked={extraSkills.includes(s)} disabled={!extraSkills.includes(s) && taken.has(s)}
                        onChange={() => toggle(extraSkills, setExtraSkills, s, race.extra_skills ?? 0)} />
                      {title(s)}
                    </label>
                  ))}
                </div>
              </>
            )}
            <h4>Background</h4>
            <label>Background name<input value={background} placeholder="e.g. Soldier, Sage, Acolyte, Urchin" onChange={(e) => setBackground(e.target.value)} /></label>
            <small className="muted">Choose 2 skills your background taught you.</small>
            <div className="checks">
              {Object.keys(data.skills).map((s) => (
                <label key={s} className="check">
                  <input type="checkbox" checked={bgSkills.includes(s)} disabled={!bgSkills.includes(s) && taken.has(s)}
                    onChange={() => toggle(bgSkills, setBgSkills, s, 2)} />
                  {title(s)}
                </label>
              ))}
            </div>
            {!!cls.expertise && (
              <>
                <h4>Expertise · choose {cls.expertise} (double proficiency)</h4>
                <div className="checks">
                  {proficient.map((s) => (
                    <label key={s} className="check">
                      <input type="checkbox" checked={expertise.includes(s)} onChange={() => toggle(expertise, setExpertise, s, cls.expertise ?? 0)} />
                      {title(s)}
                    </label>
                  ))}
                </div>
              </>
            )}
            {!!race?.extra_languages && (
              <label>Extra language<input value={language} placeholder="e.g. Dwarvish, Goblin, Draconic" onChange={(e) => setLanguage(e.target.value)} /></label>
            )}
          </>
        )}

        {step === "Spells" && (
          <>
            {race?.bonus_cantrip && (
              <>
                <h4>{race.name} cantrip · choose 1 wizard cantrip</h4>
                <SpellPicker spells={spellList(0, "wizard")} picked={raceCantrip ? [raceCantrip] : []} max={1} picks={raceCantrip ? 1 : 0}
                  onToggle={(id) => setRaceCantrip(raceCantrip === id ? "" : id)} />
              </>
            )}
            {casting && (
              <>
                <h4>Cantrips · choose {casting.cantrips}</h4>
                <SourceFilter sources={guide.sources} value={source} onChange={setSource} />
                <SpellPicker spells={matchesSource(undefined, source) ? spellList(0, casting.list) : []} picked={cantrips} max={casting.cantrips}
                  lib={(guide.options.spell ?? []).filter((o) => o.level === 0 && matchesSource(o.source, source))} libPicked={libCantrips} picks={cantrips.length + libCantrips.length}
                  onToggle={(id) => toggle(cantrips, setCantrips, id, casting.cantrips - libCantrips.length)}
                  onToggleLib={(id) => toggle(libCantrips, setLibCantrips, id, casting.cantrips - cantrips.length)} />
                <h4>
                  1st-level spells · choose {spellTarget}{" "}
                  <small className="muted">
                    {casting.spellbook ? "for your spellbook" : casting.prepared ? `prepared (${title(casting.ability)} modifier + 1)` : "known"}
                  </small>
                </h4>
                {casting.always && <p className="muted small">Always prepared for your domain: {casting.always.map((id) => data.spells.find((s) => s.id === id)?.name).join(", ")}.</p>}
                <SpellPicker spells={matchesSource(undefined, source) ? spellList(1, casting.list).filter((s) => !casting.always?.includes(s.id)) : []} picked={spellPicks} max={spellTarget}
                  lib={(guide.options.spell ?? []).filter((o) => o.level === 1 && matchesSource(o.source, source))} libPicked={libSpells} picks={spellPicks.length + libSpells.length}
                  onToggle={(id) => toggle(spellPicks, setSpellPicks, id, spellTarget - libSpells.length)}
                  onToggleLib={(id) => toggle(libSpells, setLibSpells, id, spellTarget - spellPicks.length)} />
              </>
            )}
          </>
        )}

        {step === "Details" && (
          <>
            <label>Name<input value={name} autoFocus onChange={(e) => setName(e.target.value)} /></label>
            <label>Alignment<input value={alignment} placeholder="e.g. Neutral Good" onChange={(e) => setAlignment(e.target.value)} /></label>
          </>
        )}

        {step === "Backstory" && (
          <>
            <label>Backstory <small className="muted">Optional. A few sentences: where you come from, what shaped you, what you want. The DM reads this, so hooks you write here can show up in the story.</small>
              <textarea className="backstory-box" rows={7} maxLength={MAX_BACKSTORY} value={backstory} autoFocus
                placeholder="e.g. Raised in a river town, you left after the flood took your family's ferry. You carry your father's lantern and want to know who cut the mooring ropes."
                onChange={(e) => setBackstory(e.target.value)} />
            </label>
            <div className="small muted">{backstory.length}/{MAX_BACKSTORY}</div>
            <div>
              <button onClick={suggest} disabled={suggesting}>{suggesting ? "Asking the model…" : "Suggest one"}</button>{" "}
              <small className="muted">Asks your local model for a short draft from your race, class and background{premise ? " and the campaign" : ""}. You can edit it.</small>
            </div>
            {suggestError && <div className="error-banner">{suggestError}</div>}
            {suggestion && (
              <div className="hero-banner">
                <strong>Suggested</strong>
                <p className="backstory">{suggestion}</p>
                <button onClick={() => { setBackstory(suggestion.slice(0, MAX_BACKSTORY)); setSuggestion(null); }}>Replace mine with this</button>{" "}
                <button onClick={() => setSuggestion(null)}>Discard</button>
              </div>
            )}
          </>
        )}

        {step === "Review" && preview && (
          <div className="review">
            <h3>{preview.name}</h3>
            <div className="muted">Level 1 {preview.race} {preview.class}{preview.background && ` · ${preview.background}`}</div>
            <div className="vitals">
              <div className="vital"><span>HP</span><strong>{preview.max_hp}</strong></div>
              <div className="vital"><span>AC</span><strong>{preview.ac}</strong></div>
              <div className="vital"><span>Speed</span><strong>{preview.speed}</strong></div>
              <div className="vital"><span>Init</span><strong>{fmt(mod(preview.abilities.dexterity))}</strong></div>
            </div>
            <div className="abilities">
              {abilities.map((a) => (
                <div key={a} className="ability"><span>{ABBR(a)}</span><strong>{fmt(mod(preview.abilities[a as keyof typeof preview.abilities]))}</strong><small>{preview.abilities[a as keyof typeof preview.abilities]}</small></div>
              ))}
            </div>
            <h4>Attacks</h4>
            <ul className="trait-list">{preview.attacks.map((x) => <li key={x.name}><strong>{x.name}</strong> {fmt(x.to_hit)} · {x.damage} {x.damage_type}</li>)}</ul>
            <h4>Skills</h4>
            <p className="small">{preview.skill_proficiencies.map(title).join(", ")}{preview.skill_expertise.length ? ` (expertise: ${preview.skill_expertise.map(title).join(", ")})` : ""}</p>
            {(preview.library_options ?? []).length > 0 && (
              <>
                <h4>Guidebook options</h4>
                <ul className="trait-list">{preview.library_options!.map((o) => <li key={o.kind + o.name}><strong>{o.name}</strong> <SourceTag source={o.source} title={o.book} /> <DmBadge /></li>)}</ul>
              </>
            )}
            {preview.spells.length > 0 && (<><h4>Spells</h4><ul className="trait-list">{preview.spells.map((s) => <li key={s}>{s}</li>)}</ul></>)}
            <h4>Features</h4>
            <ul className="trait-list">{preview.features.map((f) => <li key={f}>{f}</li>)}</ul>
            <p className="muted small">Inventory: {preview.inventory.join(", ")} · {preview.gold} gp</p>
          </div>
        )}
      </div>

      {(error || (blocker && step !== "Review")) && <div className={error ? "error-banner" : "muted small"}>{error || blocker}</div>}
      <div className="form-actions">
        <button onClick={idx === 0 ? (keep ? () => { setKeep(false); setIntro(true); } : onClose) : () => go(steps[idx - 1])}>{idx === 0 ? (keep ? "Back" : "Cancel") : "Back"}</button>
        {step === "Review" ? (
          <button className="primary" disabled={!preview || saving} onClick={async () => {
            setSaving(true);
            try { await onDone(preview!); } catch (e) { setError(String((e as Error).message)); } finally { setSaving(false); }
          }}>
            {doneLabel}
          </button>
        ) : (
          <button className="primary" disabled={!!blocker} onClick={() => go(steps[idx + 1])}>Next</button>
        )}
      </div>
    </Shell>
  );
}

/** SRD spells, then (when a guidebook is indexed) its spells with the source tag and badge; `picks` counts both. */
function SpellPicker({ spells, picked, max, picks, onToggle, lib = [], libPicked = [], onToggleLib }: {
  spells: SrdSpell[]; picked: string[]; max: number; picks: number; onToggle: (id: string) => void;
  lib?: GuidebookOption[]; libPicked?: number[]; onToggleLib?: (id: number) => void;
}) {
  return (
    <div className="spell-list">
      {spells.map((s) => (
        <label key={s.id} className={`spell ${picked.includes(s.id) ? "on" : ""}`}>
          <input type="checkbox" checked={picked.includes(s.id)} disabled={!picked.includes(s.id) && picks >= max} onChange={() => onToggle(s.id)} />
          <span><strong>{s.name}</strong> <span className="muted small">{s.summary}</span></span>
        </label>
      ))}
      {lib.map((o) => (
        <label key={`lib-${o.id}`} className={`spell ${libPicked.includes(o.id) ? "on" : ""}`}>
          <input type="checkbox" checked={libPicked.includes(o.id)} disabled={!libPicked.includes(o.id) && picks >= max} onChange={() => onToggleLib?.(o.id)} />
          <span><strong>{o.name}</strong> <SourceTag source={o.source} title={o.book} /> <DmBadge /> <span className="muted small">{o.summary}</span></span>
        </label>
      ))}
    </div>
  );
}

function Shell({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal wizard" onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="link" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}
