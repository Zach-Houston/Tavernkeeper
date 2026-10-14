export interface CodexEntry {
  name: string;
  text: string;
  source: string;
  section: string;
}

// Mirrors CODEX_SECTIONS and its heading hints in backend/app/notebook.py.
export const CODEX_SECTIONS: { key: string; title: string; hints: string[]; empty: string }[] = [
  { key: "people", title: "People", hints: ["people", "person", "npc", "character"], empty: "Nobody yet." },
  { key: "places", title: "Places", hints: ["place", "location"], empty: "Nowhere yet." },
  { key: "creatures", title: "Creatures", hints: ["creature", "monster", "beast", "bestiary"], empty: "No creatures yet." },
  { key: "lore", title: "Lore", hints: ["lore", "history", "knowledge"], empty: "No lore yet." },
];

const SOURCE_RE = /\s*\(Source:\s*([\s\S]+?)\.?\)\s*$/i;

export function parseCodex(text: string): Record<string, CodexEntry[]> {
  const out: Record<string, CodexEntry[]> = Object.fromEntries(CODEX_SECTIONS.map((s) => [s.key, []]));
  let section: string | null = null;
  let last: CodexEntry | null = null;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("#")) {
      const title = line.replace(/^#+/, "").trim().toLowerCase();
      section = CODEX_SECTIONS.find((s) => s.hints.some((h) => title.includes(h)))?.key ?? null;
      last = null;
      continue;
    }
    if (!section) continue;
    if (line.startsWith("-") || line.startsWith("*")) {
      const body = line.slice(1).trim();
      const colon = body.indexOf(":");
      const name = (colon >= 0 ? body.slice(0, colon) : body).replace(/\*/g, "").trim();
      last = { name, text: colon >= 0 ? body.slice(colon + 1).trim() : "", source: "", section };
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

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/**
 * Lookup for linking names in narration to codex entries. Each entry matches its full name, and
 * people and places also match a distinctive first word ("Corwin" for "Corwin Ashby") when no
 * other entry shares it.
 */
export function codexIndex(text: string): { pattern: RegExp | null; byKey: Map<string, CodexEntry> } {
  const byKey = new Map<string, CodexEntry>();
  const firstWords = new Map<string, CodexEntry[]>();
  for (const entries of Object.values(parseCodex(text))) {
    for (const e of entries) {
      const full = e.name.replace(/\s*\(.*\)\s*$/, "").trim();
      if (full.length >= 3) byKey.set(full.toLowerCase(), e);
      const first = full.split(/\s+/)[0];
      if ((e.section === "people" || e.section === "places") && full.includes(" ") && first.length >= 4
          && /^[A-Z]/.test(first) && !/^(The|A|An|Old|Sister|Brother|Reeve|Lord|Lady|Captain)$/i.test(first)) {
        firstWords.set(first.toLowerCase(), [...(firstWords.get(first.toLowerCase()) ?? []), e]);
      }
    }
  }
  for (const [word, entries] of firstWords) {
    if (entries.length === 1 && !byKey.has(word)) byKey.set(word, entries[0]);
  }
  const keys = [...byKey.keys()].sort((a, b) => b.length - a.length);
  const pattern = keys.length ? new RegExp(`\\b(${keys.map(escapeRe).join("|")})\\b`, "gi") : null;
  return { pattern, byKey };
}
