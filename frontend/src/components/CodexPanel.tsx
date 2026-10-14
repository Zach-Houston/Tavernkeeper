import { useEffect, useMemo, useState } from "react";

interface Entry {
  name: string;
  text: string;
  source: string;
}

// Mirrors CODEX_SECTIONS and its heading hints in backend/app/notebook.py.
const SECTIONS: { key: string; title: string; hints: string[]; empty: string }[] = [
  { key: "people", title: "People", hints: ["people", "person", "npc", "character"], empty: "Nobody yet." },
  { key: "places", title: "Places", hints: ["place", "location"], empty: "Nowhere yet." },
  { key: "creatures", title: "Creatures", hints: ["creature", "monster", "beast", "bestiary"], empty: "No creatures yet." },
  { key: "lore", title: "Lore", hints: ["lore", "history", "knowledge"], empty: "No lore yet." },
];

const SOURCE_RE = /\s*\(Source:\s*([\s\S]+?)\.?\)\s*$/i;

function parseCodex(text: string): Record<string, Entry[]> {
  const out: Record<string, Entry[]> = Object.fromEntries(SECTIONS.map((s) => [s.key, []]));
  let section: string | null = null;
  let last: Entry | null = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("#")) {
      const title = line.replace(/^#+/, "").trim().toLowerCase();
      section = SECTIONS.find((s) => s.hints.some((h) => title.includes(h)))?.key ?? null;
      last = null;
      continue;
    }
    if (!section) continue;
    if (line.startsWith("-") || line.startsWith("*")) {
      const body = line.slice(1).trim();
      const colon = body.indexOf(":");
      const name = (colon >= 0 ? body.slice(0, colon) : body).replace(/\*/g, "").trim();
      last = { name, text: colon >= 0 ? body.slice(colon + 1).trim() : "", source: "" };
      out[section].push(last);
    } else if (last) {
      last.text = `${last.text} ${line}`.trim();
    }
  }
  for (const entries of Object.values(out)) {
    for (const e of entries) {
      const m = SOURCE_RE.exec(e.text);
      if (m) {
        e.source = m[1];
        e.text = e.text.slice(0, m.index).trim();
      }
    }
  }
  return out;
}

interface Props {
  name: string;
  codex: string;
  onSave: (codex: string) => Promise<void>;
}

export function CodexPanel({ name, codex, onSave }: Props) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(codex);
  const [query, setQuery] = useState("");
  const [saving, setSaving] = useState(false);
  const sections = useMemo(() => parseCodex(codex), [codex]);

  useEffect(() => {
    if (!editing) setDraft(codex);
  }, [codex, editing]);

  if (editing) {
    return (
      <form
        className="sheet editor"
        onSubmit={async (e) => {
          e.preventDefault();
          setSaving(true);
          try {
            await onSave(draft);
            setEditing(false);
          } finally {
            setSaving(false);
          }
        }}
      >
        <label>
          Codex
          <small className="muted">
            One entry per line under ## People, ## Places, ## Creatures or ## Lore, written as
            "- Name: what {name} knows (Source: how they learned it.)". The DM treats this as {name}'s
            knowledge, so whatever you write here, {name} knows.
          </small>
          <textarea rows={24} value={draft} onChange={(e) => setDraft(e.target.value)} />
        </label>
        <div className="form-actions">
          <button type="button" onClick={() => { setDraft(codex); setEditing(false); }}>Cancel</button>
          <button type="submit" className="primary" disabled={saving || draft === codex}>Save codex</button>
        </div>
      </form>
    );
  }

  const q = query.trim().toLowerCase();
  const matches = (e: Entry) => !q || `${e.name} ${e.text} ${e.source}`.toLowerCase().includes(q);

  return (
    <div className="sheet codex">
      <div className="sheet-head">
        <div>
          <h3>Codex</h3>
          <div className="muted small">
            What {name} knows or believes. Beliefs can be wrong. Updated after each turn.
          </div>
        </div>
        <button className="link" onClick={() => setEditing(true)}>Edit</button>
      </div>
      <input
        className="codex-search"
        type="search"
        placeholder="Search the codex"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {SECTIONS.map((s) => {
        const entries = sections[s.key].filter(matches);
        if (q && entries.length === 0) return null;
        return (
          <section key={s.key}>
            <h4>{s.title} · {sections[s.key].length}</h4>
            {entries.length === 0 ? (
              <p className="muted small">{s.empty}</p>
            ) : (
              <ul className="codex-entries">
                {entries.map((e) => (
                  <li key={e.name}>
                    <strong>{e.name}</strong>
                    {e.text && <p>{e.text}</p>}
                    {e.source && <small className="muted">{e.source}</small>}
                  </li>
                ))}
              </ul>
            )}
          </section>
        );
      })}
    </div>
  );
}
