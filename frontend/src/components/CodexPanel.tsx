import { useEffect, useMemo, useState } from "react";
import { CODEX_SECTIONS as SECTIONS, codexHistory, parseCodex, type CodexEntry as Entry, type CodexFact } from "../codex";

interface Props {
  name: string;
  codex: string;
  onSave: (codex: string) => Promise<void>;
}

/** How the hero learned about something, oldest first. */
export function CodexFacts({ facts }: { facts: CodexFact[] }) {
  if (facts.length === 0) return null;
  return (
    <ol className="codex-facts">
      {facts.map((f, i) => (
        <li key={i}>
          {f.source && <span className="muted">{f.source}{f.fact ? ": " : ""}</span>}
          {f.fact}
        </li>
      ))}
    </ol>
  );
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
            One entry per line under ## People, ## Places, ## Creatures, ## Items or ## Lore, written as
            "- Name: what {name} believes now", followed by indented "  - Day 1, told by Marta: what was
            learned" lines, oldest first. The DM treats this as {name}'s knowledge, so whatever you write
            here, {name} knows.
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
  const matches = (e: Entry) =>
    !q || [e.name, e.summary, e.source, ...e.facts.flatMap((f) => [f.source, f.fact])].join(" ").toLowerCase().includes(q);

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
                {entries.map((e) => {
                  const history = codexHistory(e);
                  return (
                    <li key={e.name}>
                      <strong>{e.name}</strong>
                      {e.summary && <p>{e.summary}</p>}
                      {history.length > 0 && (
                        <details open={!!q && history.some((f) => `${f.source} ${f.fact}`.toLowerCase().includes(q))}>
                          <summary className="muted small">How you know ({history.length})</summary>
                          <CodexFacts facts={history} />
                        </details>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        );
      })}
    </div>
  );
}
