export interface CodexFact {
  source: string;
  fact: string;
}

/** What the hero believes now (summary) and how they came to know it (facts, oldest first). */
export interface CodexEntry {
  name: string;
  summary: string;
  /** Only set for one-line entries in the older "- Name: text (Source: how.)" form. */
  source: string;
  facts: CodexFact[];
  section: string;
}

// Mirrors CODEX_SECTIONS and its heading hints in backend/app/notebook.py.
export const CODEX_SECTIONS: { key: string; title: string; hints: string[]; empty: string }[] = [
  { key: "people", title: "People", hints: ["people", "person", "npc", "character"], empty: "Nobody yet." },
  { key: "places", title: "Places", hints: ["place", "location"], empty: "Nowhere yet." },
  { key: "creatures", title: "Creatures", hints: ["creature", "monster", "beast", "bestiary"], empty: "No creatures yet." },
  { key: "items", title: "Items", hints: ["item", "artifact", "treasure"], empty: "No notable items yet." },
  { key: "lore", title: "Lore", hints: ["lore", "history", "knowledge"], empty: "No lore yet." },
];

const SOURCE_RE = /\s*\(Source:\s*([^)]*?)\.?\s*\)\s*$/i;

/** Mirrors parse_codex in backend/app/notebook.py: indented "- source: fact" lines are an entry's history. */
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
    const bullet = line.startsWith("-") || line.startsWith("*");
    if (bullet && last && /^\s/.test(raw)) {
      const body = line.slice(1).trim();
      const colon = body.indexOf(":");
      last.facts.push(colon >= 0
        ? { source: body.slice(0, colon).trim(), fact: body.slice(colon + 1).trim() }
        : { source: "", fact: body });
    } else if (bullet) {
      const body = line.slice(1).trim();
      const colon = body.indexOf(":");
      const name = (colon >= 0 ? body.slice(0, colon) : body).replace(/\*/g, "").trim();
      last = { name, summary: colon >= 0 ? body.slice(colon + 1).trim() : "", source: "", facts: [], section };
      out[section].push(last);
    } else if (last) {
      const fact = last.facts[last.facts.length - 1];
      if (fact) fact.fact = `${fact.fact} ${line}`.trim();
      else last.summary = `${last.summary} ${line}`.trim();
    }
  }
  for (const entries of Object.values(out)) {
    for (const e of entries) {
      const m = SOURCE_RE.exec(e.summary);
      if (m) {
        e.source = m[1];
        e.summary = e.summary.slice(0, m.index).trim();
      }
    }
  }
  return out;
}

/** An entry's history as one list, with a one-line entry's own source standing in for its first fact. */
export function codexHistory(e: CodexEntry): CodexFact[] {
  return e.facts.length || !e.source ? e.facts : [{ source: e.source, fact: "" }];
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
