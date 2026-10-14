import { useState } from "react";
import type { Campaign } from "../types";

type Fields = Pick<
  Campaign,
  "name" | "description" | "setting" | "dm_notes" | "journal" | "opening" | "chronicle"
>;

const FIELDS: { key: keyof Fields; label: string; hint: string; rows: number; spoiler?: boolean }[] = [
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
  { key: "opening", label: "Opening scene", hint: "Direction for the DM's very first narration.", rows: 4 },
];

interface Props {
  campaign: Campaign;
  onSave: (fields: Partial<Fields>) => Promise<void>;
  /** Resolves true if anything was condensed. */
  onCondense: () => Promise<boolean>;
  onDelete: () => void;
}

/** Remount (via key) to reset the draft when the campaign or its chronicle changes. */
export function CampaignPanel({ campaign, onSave, onCondense, onDelete }: Props) {
  const [draft, setDraft] = useState<Fields>({
    name: campaign.name,
    description: campaign.description,
    setting: campaign.setting,
    dm_notes: campaign.dm_notes,
    journal: campaign.journal,
    opening: campaign.opening,
    chronicle: campaign.chronicle,
  });
  const [showSpoilers, setShowSpoilers] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [condensing, setCondensing] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const dirty = (Object.keys(draft) as (keyof Fields)[]).some((k) => draft[k] !== campaign[k]);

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
              Reveal DM secrets
            </button>
          ) : f.rows === 1 ? (
            <input value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })} />
          ) : (
            <textarea
              rows={f.rows}
              value={draft[f.key]}
              placeholder={f.key === "chronicle" ? "Nothing condensed yet. This fills in automatically as the campaign grows." : undefined}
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
