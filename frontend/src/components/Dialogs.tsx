import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, streamFromLibrary, streamGenerate } from "../api";
import { CharacterWizard } from "./CharacterWizard";
import { LevelUpDialog } from "./LevelUpDialog";
import { LibrarySection } from "./LibrarySection";
import type { AdventureList, Campaign, Character, GenerateEvent, CampaignSummary, Settings, Status, Template } from "../types";

export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal" onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="link" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

const GENERATE = "__generate";
const LIBRARY = "__library";
const GENERATE_STEPS = 6;

export function NewCampaignDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (c: Campaign) => void;
}) {
  const [lib, setLib] = useState<AdventureList | null>(null);
  const [libState, setLibState] = useState<"loading" | "ready" | "error">("loading");
  const [book, setBook] = useState("");
  const [chapter, setChapter] = useState<number | null>(null);
  const [fits, setFits] = useState(false);
  const [templates, setTemplates] = useState<Template[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [name, setName] = useState("");
  const [premise, setPremise] = useState("");
  const [startLevel, setStartLevel] = useState<number | null>(null);   // null: the default for what is picked
  const [draft, setDraft] = useState<Character | null>(null);          // an unsaved hero being levelled to the starting level
  const advanced = useRef(false);
  const [building, setBuilding] = useState(false);          // the character wizard is open
  const [hero, setHero] = useState<Character | null>(null); // the built hero (kept so a failed create can be retried)
  const [leveled, setLeveled] = useState<Character | null>(null); // that hero levelled up to the starting level (used only while it still matches)
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<{ label: string; step: number }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const loadLib = () => {
    setLibState("loading");
    api.adventures().then((l) => { setLib(l); setLibState("ready"); }).catch(() => setLibState("error"));
  };

  useEffect(() => {
    api.templates().then((ts) => {
      setTemplates(ts);
      setSelected(ts.find((t) => t.id !== "blank")?.id ?? ts[0]?.id ?? "blank");
    });
    loadLib();
    return () => abortRef.current?.abort();
  }, []);

  const fromLibrary = selected === LIBRARY;
  const generating = selected === GENERATE || fromLibrary;
  const adventures = (lib?.adventures ?? []).filter(
    (a) => !fits || ((a.level_min == null || a.level_min <= (startLevel ?? 1)) && (a.level_max == null || a.level_max >= (startLevel ?? 1))),
  );
  const chosen = adventures.find((a) => a.path === book);
  const realChapters = (chosen?.chapters ?? []).filter((c) => !c.matter);
  const startChapter = chapter ?? chosen?.first_chapter ?? realChapters[0]?.chapter ?? null;
  const lookupOff = lib != null && !lib.lookup_allowed;
  // the starting level: the chosen chapter's lowest level for a library adventure, else 1
  const defaultLevel = fromLibrary ? Math.min(20, Math.max(1, realChapters.find((c) => c.chapter === startChapter)?.level_min ?? chosen?.level_min ?? 1)) : 1;
  const level = startLevel ?? defaultLevel;
  useEffect(() => setStartLevel(null), [selected, book, chapter]);   // a new pick brings its own default
  useEffect(() => { setHero(null); setLeveled(null); }, [book, chapter]);   // the built hero belonged to the old pick's premise

  const choose = (id: string) => { setSelected(id); setHero(null); setLeveled(null); };
  /** Create the campaign with the hero as the form stands now: level it first when it is below the starting level. */
  const go = () => {
    if (!hero) { setBuilding(true); return; }
    if (leveled && leveled.level === level) void create(leveled);
    else if (hero.level < level) setDraft(hero);
    else void create(hero);
  };
  const template = templates.find((t) => t.id === selected);
  /** What the hero is starting, for the backstory suggestion. */
  const premiseFor = () =>
    selected === GENERATE ? premise.trim()
      : fromLibrary ? [chosen?.title, realChapters.find((c) => c.chapter === startChapter)?.title].filter(Boolean).join(": ")
        : template?.id === "blank" ? "" : [template?.name, template?.description].filter(Boolean).join(". ");

  const create = async (character: Character) => {
    setBusy(true);
    setError(null);
    try {
      if (!generating) {
        onCreated(await api.createCampaign(selected, name || undefined, character));
        return;
      }
      setProgress([]);
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      let created: Campaign | null = null;
      const onEvent = (e: GenerateEvent) => {
          if (e.type === "progress") setProgress((p) => [...p, { label: e.label, step: e.step }]);
          else if (e.type === "campaign") created = e.campaign;
          else if (e.type === "error") setError(e.error);
      };
      if (fromLibrary) await streamFromLibrary({ book, chapter: startChapter ?? undefined, level, name: name || undefined, character }, onEvent, ctrl.signal);
      else await streamGenerate({ premise, level, name: name || undefined, character }, onEvent, ctrl.signal);
      if (created) onCreated(created);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(String((e as Error).message));
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  if (draft && draft.level < level) {
    // walk the unsaved hero up to the starting level with the real level-up dialog, one level at a time
    const next = draft.level + 1;
    return (
      <LevelUpDialog
        key={draft.level}
        campaignId={0}
        character={draft}
        mode="apply"
        note={`Starting level ${level}: you are choosing level ${next} of ${level}. The hero starts the campaign at level ${level}.`}
        loadInfo={() => api.draftLevelPlan(draft)}
        onSubmit={async (_mode, choices) => {
          const out = await api.draftLevelUp(draft, choices);
          if (out.ok) {
            advanced.current = true;
            if (out.character.level >= level) { setDraft(null); setLeveled(out.character); void create(out.character); }
            else setDraft(out.character);
          }
          return { ok: out.ok, text: out.text, message: null, character: out.character };
        }}
        onClose={() => {
          if (advanced.current) { advanced.current = false; return; }
          setDraft(null);       // cancelled: back to the New campaign dialog, the built hero kept
        }}
      />
    );
  }

  if (building) {
    return (
      <CharacterWizard
        heroTemplate={template?.hero ? { name: template.name, hero: template.hero } : undefined}
        premise={premiseFor()}
        doneLabel="Create campaign"
        onClose={() => setBuilding(false)}
        onDone={async (c) => {
          setBuilding(false);
          setHero(c);
          setLeveled(null);
          if (c.level < level) { setDraft(c); return; }   // level it up first (the dialog creates the campaign at the end)
          void create(c);
        }}
      />
    );
  }

  return (
    <Modal title="New campaign" onClose={onClose}>
      <div className="templates">
        <button
          className={`template generate ${generating ? "selected" : ""}`}
          onClick={() => choose(GENERATE)}
          disabled={busy}
        >
          <strong>✨ Generate from a premise</strong>
          <span>
            Describe the adventure you want. The model designs the setting, two to four interlocking
            plot threads with clues, NPCs with secrets, and the DM's starting notebook. Takes about 30 seconds.
          </span>
        </button>
        <button
          className={`template generate ${fromLibrary ? "selected" : ""}`}
          onClick={() => {
            if (libState === "error") loadLib();
            else if (libState === "ready" && lib && lib.adventures.length > 0) choose(LIBRARY);
          }}
          disabled={busy || libState === "loading" || (libState === "ready" && (!lib || lib.adventures.length === 0))}
        >
          <strong>📚 From a library adventure</strong>
          <span>
            {libState === "loading"
              ? "Checking your library…"
              : libState === "error"
                ? "Couldn't read your library. Click to try again."
                : lib && lib.adventures.length === 0
                  ? "Set a library folder in Settings first"
                  : "Play one of the adventures from your own library. The DM gets the passages for the current chapter, area and people each turn, never the whole book."}
          </span>
        </button>
        {templates.map((t) => (
          <button
            key={t.id}
            className={`template ${selected === t.id ? "selected" : ""}`}
            onClick={() => choose(t.id)}
            disabled={busy}
          >
            <strong>{t.name}</strong>
            <span>{t.description}</span>
          </button>
        ))}
      </div>
      {fromLibrary && (
        <>
          {lookupOff && <div className="error-banner">{lib?.reason}</div>}
          <label className="check">
            <input type="checkbox" checked={fits} disabled={busy} onChange={(e) => setFits(e.target.checked)} /> Fits my level
          </label>
          <div className="templates">
            {adventures.map((a) => (
              <button
                key={a.path}
                className={`template ${book === a.path ? "selected" : ""}`}
                disabled={busy}
                onClick={() => { setBook(a.path); setChapter(a.first_chapter); }}
              >
                <strong>{a.title}</strong>
                <span>
                  {a.chapters.filter((c) => !c.matter).length} {a.chapters.filter((c) => !c.matter).length === 1 ? "chapter" : "chapters"} · {a.pages} pages
                  {a.level_min != null && ` · ${a.level_max != null && a.level_max !== a.level_min ? `levels ${a.level_min}-${a.level_max}` : `level ${a.level_min}`}${a.level_src === "monsters" ? " (est.)" : ""}`}
                </span>
              </button>
            ))}
            {adventures.length === 0 && <small className="muted">No adventure fits that level. Untick "Fits my level" to see them all.</small>}
          </div>
          {chosen && (
            <label>
              Start at chapter
              <select value={startChapter ?? ""} disabled={busy} onChange={(e) => setChapter(parseInt(e.target.value, 10))}>
                {realChapters.map((c, i) => (
                  <option key={c.chapter} value={c.chapter} title={c.level_src === "estimated" ? "estimated from the adventure's range" : c.level_src === "outline" ? "from a checked outline" : undefined}>
                    {i + 1}. {c.title}
                    {c.level_min != null ? ` (${c.level_max != null && c.level_max !== c.level_min ? `levels ${c.level_min}-${c.level_max}` : `level ${c.level_min}`}${c.level_src === "estimated" ? " (est.)" : ""})` : ""}
                  </option>
                ))}
              </select>
              {startChapter != null && chosen.first_chapter != null && startChapter > chosen.first_chapter && (
                <small className="muted">
                  The DM gets a short catch-up note for the earlier chapters; you can edit it on the Campaign tab (Pinned notes).
                </small>
              )}
            </label>
          )}
        </>
      )}
      {selected === GENERATE && (
        <>
          <label>
            Premise
            <textarea
              rows={4}
              value={premise}
              disabled={busy}
              onChange={(e) => setPremise(e.target.value)}
              placeholder="e.g. A smuggler's port where the tide brings in drowned sailors who walk ashore at night. Gritty, a little cosmic horror."
            />
          </label>
        </>
      )}
      <label>
        Starting level
        <input
          type="number"
          min={1}
          max={20}
          value={level}
          disabled={busy}
          onChange={(e) => setStartLevel(Math.min(20, Math.max(1, parseInt(e.target.value, 10) || 1)))}
        />
        <small className="muted">
          {fromLibrary ? "Defaults to the chosen chapter's lowest level. " : ""}
          Above 1, you build a level 1 hero and then choose each level-up (hit points, subclass, ability scores, spells…) before the campaign starts.
        </small>
      </label>
      <p className="muted small">
        {hero
          ? <>Your hero: <strong>{hero.name}</strong>, {hero.race} {hero.class}. <button className="link" disabled={busy} onClick={() => setBuilding(true)}>Change</button></>
          : "Next you build your character: race, class, abilities, background and backstory. The campaign is made for them."}
      </p>
      <label>
        Campaign name <small className="muted">(optional)</small>
        <input
          value={name}
          disabled={busy}
          onChange={(e) => setName(e.target.value)}
          placeholder={generating ? "Let the model name it" : templates.find((t) => t.id === selected)?.name}
        />
      </label>
      {generating && busy && (
        <ol className="gen-progress">
          {progress.map((p, i) => (
            <li key={p.step} className={i === progress.length - 1 ? "current" : "done"}>{p.label}</li>
          ))}
          {progress.length === 0 && <li className="current">Waking up the model…</li>}
          <li className="count">{Math.max(0, progress.length - 1)} of {GENERATE_STEPS} done</li>
        </ol>
      )}
      {error && <div className="error-banner">{error}</div>}
      <div className="form-actions">
        <button onClick={onClose}>Cancel</button>
        <button
          className="primary"
          disabled={!selected || busy || (fromLibrary ? !chosen || lookupOff : generating && premise.trim().length < 3)}
          title={fromLibrary && lookupOff ? lib?.reason : undefined}
          onClick={go}
        >
          {busy ? (generating ? "Generating…" : "Creating…") : hero ? "Try again" : "Next: build your character"}
        </button>
      </div>
    </Modal>
  );
}

/** Ollama marks hosted models with a "cloud" tag, e.g. "glm-5:cloud" or "gpt-oss:120b-cloud". */
const isCloudModel = (m: string) => /(^|[:-])cloud$/i.test(m);

const isLocalUrl = (url: string) => {
  try {
    return ["localhost", "127.0.0.1", "[::1]", "::1"].includes(new URL(url).hostname);
  } catch {
    return true; // still being typed
  }
};

function CampaignManager({
  campaigns,
  currentId,
  onDelete,
}: {
  campaigns: CampaignSummary[];
  currentId: number | null;
  onDelete: (id: number) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  return (
    <section className="manage">
      <h4>Campaigns</h4>
      <small className="muted">Deleting removes the campaign and its entire history. This can't be undone.</small>
      {campaigns.length === 0 && <p className="muted small">No campaigns yet.</p>}
      <ul className="manage-list">
        {campaigns.map((c) => (
          <li key={c.id}>
            <div className="manage-info">
              <strong>
                {c.name}
                {c.id === currentId && <span className="badge">open</span>}
              </strong>
              <span className="muted small">
                {c.character_summary} · {c.message_count} message{c.message_count === 1 ? "" : "s"}
              </span>
            </div>
            {confirming === c.id ? (
              <div className="manage-confirm">
                <button onClick={() => setConfirming(null)} disabled={deleting === c.id}>Keep</button>
                <button
                  className="danger"
                  disabled={deleting === c.id}
                  onClick={async () => {
                    setDeleting(c.id);
                    setError(null);
                    try {
                      await onDelete(c.id);
                      setConfirming(null);
                    } catch (e) {
                      setError(String((e as Error).message));
                    } finally {
                      setDeleting(null);
                    }
                  }}
                >
                  {deleting === c.id ? "Deleting…" : "Delete for good"}
                </button>
              </div>
            ) : (
              <button className="danger-link" onClick={() => setConfirming(c.id)} aria-label={`Delete ${c.name}`}>
                Delete
              </button>
            )}
          </li>
        ))}
      </ul>
      {error && <div className="error-banner">{error}</div>}
    </section>
  );
}

export function SettingsDialog({
  status,
  campaigns,
  currentId,
  onDeleteCampaign,
  onClose,
  onSaved,
}: {
  status: Status | null;
  campaigns: CampaignSummary[];
  currentId: number | null;
  onDeleteCampaign: (id: number) => Promise<void>;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [s, setS] = useState<Settings | null>(status?.settings ?? null);
  const [error, setError] = useState<string | null>(null);
  if (!s) return null;
  const models = status?.models ?? [];

  return (
    <Modal title="Settings" onClose={onClose}>
      <label>
        Ollama URL
        <input value={s.ollama_url} onChange={(e) => setS({ ...s, ollama_url: e.target.value })} />
      </label>
      <label>
        Model
        {models.length ? (
          <select value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })}>
            {!models.includes(s.model) && <option value={s.model}>{s.model} (not installed)</option>}
            <optgroup label="Local (runs on this computer)">
              {models.filter((m) => !isCloudModel(m)).map((m) => <option key={m} value={m}>{m}</option>)}
            </optgroup>
            {models.some(isCloudModel) && (
              <optgroup label="Cloud (sends your game to Ollama's servers)">
                {models.filter(isCloudModel).map((m) => <option key={m} value={m}>{m} (cloud)</option>)}
              </optgroup>
            )}
          </select>
        ) : (
          <input value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })} />
        )}
        {isCloudModel(s.model) && (
          <small className="warn">
            This is an Ollama cloud model: your campaign is sent to Ollama's servers and it won't work offline.
          </small>
        )}
        {!isLocalUrl(s.ollama_url) && (
          <small className="warn">
            The Ollama URL isn't on this computer, so your campaign is sent over the network.
          </small>
        )}
      </label>
      <label>
        Temperature: {s.temperature.toFixed(2)}
        <small className="muted">Higher is more creative, lower is more consistent.</small>
        <input type="range" min={0} max={1.5} step={0.05} value={s.temperature} onChange={(e) => setS({ ...s, temperature: parseFloat(e.target.value) })} />
      </label>
      <label>
        Context window (tokens)
        <small className="muted">How much of the campaign the model can see at once. Larger uses more VRAM.</small>
        <select value={s.num_ctx} onChange={(e) => setS({ ...s, num_ctx: parseInt(e.target.value, 10) })}>
          {[8192, 16384, 32768, 65536, 131072].map((n) => <option key={n} value={n}>{n.toLocaleString()}</option>)}
        </select>
      </label>
      <label className="check">
        <input type="checkbox" checked={s.think} onChange={(e) => setS({ ...s, think: e.target.checked })} />
        Let the model think before answering (slower, sometimes smarter)
      </label>
      <label className="check">
        <input type="checkbox" checked={s.auto_checks ?? true} onChange={(e) => setS({ ...s, auto_checks: e.target.checked })} />
        Ask for rolls: before the DM answers, check whether your action needs an ability check (about a second)
      </label>
      <label className="check">
        <input type="checkbox" checked={s.agency_check ?? true} onChange={(e) => setS({ ...s, agency_check: e.target.checked })} />
        Protect your choices: check every reply and rewrite it if the DM decided something for your character
      </label>
      <label>
        Embedding model for memory search
        <small className="muted">
          Finds earlier moments and codex entries by meaning, not just matching words. Install it once with
          {" "}<code>ollama pull {s.embed_model || "nomic-embed-text"}</code>; until then, keyword search is used.
        </small>
        <input value={s.embed_model ?? ""} placeholder="nomic-embed-text" onChange={(e) => setS({ ...s, embed_model: e.target.value })} />
        {status?.embed_available === false && s.embed_model && (
          <small className="warn">{s.embed_model} isn't installed, so memory search uses keywords only.</small>
        )}
        {status?.embed_available && <small className="muted">Installed and in use.</small>}
      </label>
      <label className="check">
        <input type="checkbox" checked={s.bookkeeper} onChange={(e) => setS({ ...s, bookkeeper: e.target.checked })} />
        Bookkeeper: after each turn, catch item and gold changes the DM forgot to tag (a few seconds)
      </label>
      <label className="check">
        <input type="checkbox" checked={s.notebook} onChange={(e) => setS({ ...s, notebook: e.target.checked })} />
        DM notebook: after each turn, record the truth behind new story threads, off-screen moves and clocks (runs while you read)
      </label>
      <label className="check">
        <input type="checkbox" checked={s.audit} onChange={(e) => setS({ ...s, audit: e.target.checked })} />
        Consistency check: every ten turns, fix contradictions between the notebook, codex and what happened (runs while you read)
      </label>
      {error && <div className="error-banner">{error}</div>}
      <div className="form-actions">
        <button onClick={onClose}>Cancel</button>
        <button
          className="primary"
          onClick={async () => {
            try {
              await api.saveSettings(s);
              onSaved();
              onClose();
            } catch (e) {
              setError(String((e as Error).message));
            }
          }}
        >
          Save
        </button>
      </div>
      <LibrarySection />
      <CampaignManager campaigns={campaigns} currentId={currentId} onDelete={onDeleteCampaign} />
    </Modal>
  );
}
