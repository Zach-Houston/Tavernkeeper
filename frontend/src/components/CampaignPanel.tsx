import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { AdventureStatus, Campaign } from "../types";

type Fields = Pick<
  Campaign,
  "name" | "description" | "setting" | "dm_notes" | "notebook" | "journal" | "opening" | "chronicle" | "atlas"
>;
type Key = keyof Fields;

const FIELDS: { key: Key; label: string; hint: string; rows: number; spoiler?: boolean }[] = [
  { key: "name", label: "Name", hint: "", rows: 1 },
  { key: "description", label: "Description", hint: "Shown in the campaign list.", rows: 3 },
  {
    key: "chronicle",
    label: "Chronicle (automatic memory)",
    hint: "The app condenses older play into this summary so the DM remembers it. You can correct it.",
    rows: 10,
  },
  {
    key: "journal",
    label: "Pinned notes",
    hint: "Things the DM must never forget: house rules, your character's goals, tone preferences.",
    rows: 4,
  },
  {
    key: "atlas",
    label: "Scene and places",
    hint: "Where your character is now, and the established layout of every place visited. Updated after every turn; the DM keeps these facts consistent.",
    rows: 8,
  },
  { key: "setting", label: "Setting & lore", hint: "World, places, gods and common knowledge the DM narrates from.", rows: 10 },
  { key: "dm_notes", label: "DM secrets", hint: "Plot, villains and twists only the DM knows. Spoilers!", rows: 10, spoiler: true },
  {
    key: "notebook",
    label: "DM notebook",
    hint: "The DM's private, evolving plan: the truth behind each thread and hint, what villains are doing off-screen, countdown clocks and the in-game time. Updated after every turn. Spoilers!",
    rows: 12,
    spoiler: true,
  },
  { key: "opening", label: "Opening scene", hint: "Direction for the DM's very first narration.", rows: 4 },
];

const pick = (c: Campaign): Fields => ({
  name: c.name,
  description: c.description,
  setting: c.setting,
  dm_notes: c.dm_notes,
  notebook: c.notebook,
  journal: c.journal,
  opening: c.opening,
  chronicle: c.chronicle,
  atlas: c.atlas ?? "",
});

interface Props {
  campaign: Campaign;
  onSave: (fields: Partial<Fields>) => Promise<void>;
  /** Resolves true if anything was condensed. */
  onCondense: () => Promise<boolean>;
  onAudit: () => Promise<void>;
  onDelete: () => void;
  /** A "What's next?" was opened, or an adventure left: the story view reloads to show (or drop) the cards. */
  onChainChange?: () => void;
}

export function CampaignPanel({ campaign, onSave, onCondense, onAudit, onDelete, onChainChange }: Props) {
  const [draft, setDraft] = useState<Fields>(pick(campaign));
  const base = useRef<Fields>(pick(campaign));
  const [showSpoilers, setShowSpoilers] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [condensing, setCondensing] = useState(false);
  const [auditing, setAuditing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The chronicle and notebook update in the background. Take new values for fields the
  // player hasn't touched, and keep their unsaved edits for the rest.
  useEffect(() => {
    const next = pick(campaign);
    setDraft((d) => {
      const merged = { ...d };
      for (const k of Object.keys(next) as Key[]) {
        if (d[k] === base.current[k]) merged[k] = next[k];
      }
      return merged;
    });
    base.current = next;
  }, [campaign]);

  const dirty = (Object.keys(draft) as Key[]).some((k) => draft[k] !== campaign[k]);

  return (
    <form
      className="sheet editor"
      onSubmit={async (e) => {
        e.preventDefault();
        setSaving(true);
        try {
          await onSave(draft);
          setSaved(true);
          setTimeout(() => setSaved(false), 1500);
        } finally {
          setSaving(false);
        }
      }}
    >
      <AdventureBlock campaign={campaign} onChainChange={onChainChange} />
      {FIELDS.map((f) => (
        <label key={f.key}>
          {f.label}
          {f.hint && <small className="muted">{f.hint}</small>}
          {f.spoiler && !showSpoilers ? (
            <button type="button" className="spoiler" onClick={() => setShowSpoilers(true)}>
              Reveal DM secrets and notebook
            </button>
          ) : f.rows === 1 ? (
            <input value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} />
          ) : (
            <textarea
              rows={f.rows}
              value={draft[f.key]}
              placeholder={
                f.key === "chronicle"
                  ? "Nothing condensed yet. This fills in automatically as the campaign grows."
                  : f.key === "notebook"
                    ? "Empty. The DM starts filling this in after its first turn."
                    : undefined
              }
              onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
            />
          )}
          {f.key === "chronicle" && (
            <button
              type="button"
              className="link align-start"
              disabled={condensing || dirty}
              title={dirty ? "Save your edits first" : "Summarize everything except the last few messages now"}
              onClick={async () => {
                setCondensing(true);
                setError(null);
                try {
                  if (!(await onCondense())) {
                    setError("Nothing to condense yet. The latest few messages always stay word for word.");
                  }
                } catch (e) {
                  setError(String((e as Error).message));
                } finally {
                  setCondensing(false);
                }
              }}
            >
              {condensing ? "Condensing…" : "Condense now"}
            </button>
          )}
        </label>
      ))}
      {showSpoilers && (
        <AuditReport
          audit={campaign.audit}
          busy={auditing}
          onRun={async () => {
            setAuditing(true);
            setError(null);
            try {
              await onAudit();
            } catch (e) {
              setError(String((e as Error).message));
            } finally {
              setAuditing(false);
            }
          }}
        />
      )}
      {error && <div className="error-banner">{error}</div>}
      <p className="muted small">
        Bestiary: {campaign.monsters.length ? campaign.monsters.join(", ") : "none"}
      </p>
      <div className="form-actions">
        <button type="button" className="danger-link" onClick={onDelete}>Delete campaign</button>
        <button type="submit" className="primary" disabled={!dirty || saving}>
          {saved ? "Saved" : "Save"}
        </button>
      </div>
    </form>
  );
}

/** The library adventure in play: chapter, level range and the sections the DM was given this turn (titles and pages only). */
function AdventureBlock({ campaign, onChainChange }: { campaign: Campaign; onChainChange?: () => void }) {
  const [info, setInfo] = useState<AdventureStatus | null>(null);
  const [hasLibrary, setHasLibrary] = useState(false);
  const [lookup, setLookup] = useState<{ ok: boolean; reason: string }>({ ok: true, reason: "" });
  const [working, setWorking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const stamp = JSON.stringify([campaign.adventure ?? null, campaign.atlas_through, campaign.chronicle_through]);
  useEffect(() => {
    let live = true;
    const load = () => {
      api.adventure(campaign.id).then((a) => live && setInfo(a)).catch(() => live && setInfo(null));
      // a campaign with no adventure only mentions the feature when there is a library to play from
      api.adventures().then((l) => {
        if (!live) return;
        setHasLibrary(l.adventures.length > 0);
        setLookup({ ok: l.lookup_allowed, reason: l.reason });
      }).catch(() => live && setHasLibrary(false));
    };
    load();
    // Lookup can be turned off, or the book removed, while this panel is open: look again now and then.
    const timer = window.setInterval(load, 15000);
    window.addEventListener("focus", load);
    return () => { live = false; window.clearInterval(timer); window.removeEventListener("focus", load); };
  }, [campaign.id, stamp]);
  if (!info) return null;
  const lore = info.lore ?? [];
  const loreText = lore.map((u) => `${u.book}, ${u.title ? u.title + ", " : ""}p. ${u.page}`).join("; ");
  const finished = info.finished_adventures ?? [];
  const chain = async (what: () => Promise<unknown>) => {
    setWorking(true);
    setProblem(null);
    try {
      await what();
      onChainChange?.();
    } catch (e) {
      setProblem(String((e as Error).message));
    } finally {
      setWorking(false);
    }
  };
  // "What's next?" and "Leave adventure" are for a campaign with a library; lookup off disables them with the reason
  const buttons = (info.active || hasLibrary) && (
    <>
      <div className="adventure-actions">
        <button
          type="button"
          disabled={working}
          title={lookup.ok ? "Offer two or three ways on: the DM writes the hooks, you pick" : `The road card works without the library. ${lookup.reason}`}
          onClick={() => chain(() => api.makeNextOffers(campaign.id, true, { hooks: false }))}
        >
          {working ? "Opening…" : "What's next?"}
        </button>
        {info.active && (
          <button
            type="button"
            className="link"
            disabled={working}
            onClick={() => {
              if (confirm(`Leave "${info.title}"? It is recorded as left and is not offered again. The story carries on.`)) {
                void chain(() => api.leaveAdventure(campaign.id));
              }
            }}
          >
            Leave adventure
          </button>
        )}
      </div>
      {problem && <small className="muted">{problem}</small>}
    </>
  );
  const finishedList = finished.length > 0 && (
    <details>
      <summary>Finished adventures ({finished.length})</summary>
      <ul className="adventure-finished">
        {finished.map((f, i) => (
          <li key={i}>{f.title} · {f.outcome === "left" ? "left" : "finished"} at level {f.level}</li>
        ))}
      </ul>
    </details>
  );
  if (!info.active) {
    if (!hasLibrary && !loreText && finished.length === 0) return null;
    return (
      <div className="adventure-block">
        <strong>Adventure</strong>
        <small className="muted">No library adventure in play. The DM is telling its own story{info.suspended ? `; ${info.suspended} is waiting for you` : ""}.</small>
        {loreText && <small className="muted">Used this turn (setting lore): {loreText}</small>}
        {finishedList}
        {buttons}
      </div>
    );
  }
  const levels = info.level_min == null ? "" : info.level_max == null || info.level_max === info.level_min
    ? ` · level ${info.level_min}` : ` · levels ${info.level_min}-${info.level_max}`;
  const levelsText = levels && info.level_est ? `${levels} (est.)` : levels;
  return (
    <div className="adventure-block">
      <strong>Adventure: {info.title}</strong>
      {info.available ? (
        <span>Chapter {info.chapter} of {info.chapters} · {info.chapter_title}{levelsText}</span>
      ) : (
        <small className="muted">
          This book is no longer in your library index. The DM runs on the campaign notes until it is indexed again.
        </small>
      )}
      {info.available && !info.lookup_allowed && <small className="muted">{info.reason}</small>}
      {info.note && <small className="muted">{info.note}</small>}
      {info.available && info.lookup_allowed && (
        <small className="muted">
          Used this turn: {info.used.length
            ? info.used.map((u) => `${u.title} (p. ${u.page})`).join("; ")
            : "nothing yet"}
        </small>
      )}
      {info.available && info.lookup_allowed && loreText && (
        <small className="muted">Setting lore used this turn: {loreText}</small>
      )}
      {info.suspended && <small className="muted">A side quest: {info.suspended} waits for you.</small>}
      {finishedList}
      {buttons}
    </div>
  );
}

interface Issue {
  document: string;
  section: string;
  name: string;
  problem: string;
  action: string;
  text: string;
  applied?: boolean;
}

function AuditReport({ audit, busy, onRun }: { audit: string; busy: boolean; onRun: () => void }) {
  let issues: Issue[] | null = null;
  try {
    issues = audit ? (JSON.parse(audit).issues as Issue[]) : null;
  } catch {
    issues = null;
  }
  return (
    <div className="audit">
      <div className="audit-head">
        <span>Consistency check</span>
        <button type="button" className="link" disabled={busy} onClick={onRun}>
          {busy ? "Checking…" : "Check now"}
        </button>
      </div>
      <small className="muted">
        Every ten turns the model compares the notebook and codex against what actually happened and fixes
        contradictions. Your hero's mistaken beliefs are left alone.
      </small>
      {issues === null ? (
        <p className="muted small">Not run yet.</p>
      ) : issues.length === 0 ? (
        <p className="muted small">Last check found no contradictions.</p>
      ) : (
        <ul className="audit-issues">
          {issues.map((i, n) => (
            <li key={n} className={i.applied ? "" : "skipped"}>
              <strong>{i.document === "codex" ? "Codex" : "Notebook"} · {i.name}</strong>
              <span>{i.problem}</span>
              <small className="muted">
                {i.applied ? (i.action === "remove" ? "Removed." : `Rewritten: ${i.text}`) : "Not applied (entry not found)."}
              </small>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
