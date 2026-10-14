import { useEffect, useState } from "react";
import type { Campaign } from "../types";

type Fields = Pick<Campaign, "name" | "description" | "setting" | "dm_notes" | "journal" | "opening">;

const FIELDS: { key: keyof Fields; label: string; hint: string; rows: number; spoiler?: boolean }[] = [
  { key: "name", label: "Name", hint: "", rows: 1 },
  { key: "description", label: "Description", hint: "Shown in the campaign list.", rows: 3 },
  { key: "journal", label: "Story so far", hint: "Your running summary. The DM always reads this, so key events, promises and names stay remembered.", rows: 6 },
  { key: "setting", label: "Setting & lore", hint: "World, places, gods and common knowledge the DM narrates from.", rows: 10 },
  { key: "dm_notes", label: "DM secrets", hint: "Plot, villains and twists only the DM knows. Spoilers!", rows: 10, spoiler: true },
  { key: "opening", label: "Opening scene", hint: "Direction for the DM's very first narration.", rows: 4 },
];

interface Props {
  campaign: Campaign;
  onSave: (fields: Partial<Fields>) => Promise<void>;
  onDelete: () => void;
}

export function CampaignPanel({ campaign, onSave, onDelete }: Props) {
  const pick = (c: Campaign): Fields => ({
    name: c.name, description: c.description, setting: c.setting,
    dm_notes: c.dm_notes, journal: c.journal, opening: c.opening,
  });
  const [draft, setDraft] = useState<Fields>(pick(campaign));
  const [showSpoilers, setShowSpoilers] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    setDraft(pick(campaign));
    setShowSpoilers(false);
  }, [campaign.id]);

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
              onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
            />
          )}
        </label>
      ))}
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
