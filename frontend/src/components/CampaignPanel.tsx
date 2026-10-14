import { useEffect, useRef, useState } from "react";
import type { Campaign } from "../types";

type Fields = Pick<
  Campaign,
  "name" | "description" | "setting" | "dm_notes" | "notebook" | "journal" | "opening" | "chronicle"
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
});

interface Props {
  campaign: Campaign;
  onSave: (fields: Partial<Fields>) => Promise<void>;
  /** Resolves true if anything was condensed. */
  onCondense: () => Promise<boolean>;
  onDelete: () => void;
}

export function CampaignPanel({ campaign, onSave, onCondense, onDelete }: Props) {
  const [draft, setDraft] = useState<Fields>(pick(campaign));
  const base = useRef<Fields>(pick(campaign));
  const [showSpoilers, setShowSpoilers] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [condensing, setCondensing] = useState(false);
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
