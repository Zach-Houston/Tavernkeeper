import type { ReactNode } from "react";
import type { CodexEntry } from "../codex";

const TAG_RE = /\[\[\s*(roll|check|save|attack|contest)\b\s*([\s\S]*?)\]\]/i;
// Sheet and combat-tracker tags show as chips or in the tracker, not inline.
const HIDDEN_TAG_RE =
  /[ \t]*\[\[\s*(damage|heal|temp\s*hp|item|gold|condition|xp|level\s*up|set|spawn|hurt|remove|end\s+combat|map|chapter|adventure\s+end)\b[\s\S]*?\]\]/gi;
const INLINE_RE =
  /(\[\[[\s\S]*?\]\])|(\*\*[^*]+\*\*)|(\*[^*\n]+\*)|("[^"\n]{2,}"|“[^”\n]{2,}”)/g;

export interface CodexLinks {
  pattern: RegExp | null;
  byKey: Map<string, CodexEntry>;
  onOpen: (entry: CodexEntry, anchor: DOMRect) => void;
}

/** Hide the DC/AC from the player; they only see what they're rolling. */
function tagLabel(kind: string, body: string): string {
  const clean = body.replace(/\s+/g, " ").trim();
  if (kind === "roll") {
    const [, label] = clean.split("|");
    return (label ?? clean).trim();
  }
  if (kind === "contest") {
    // "Athletics/Acrobatics vs Gate guard Athletics +1" -> "Athletics/Acrobatics contest vs Gate guard"
    const [mine, theirs = ""] = clean.split(/\s+(?:vs\.?|against)\s+/i);
    const who = theirs.replace(/\s*[+-]\s*\d+\s*$/, "").replace(/\s+(athletics|acrobatics|stealth|perception|insight|strength|dexterity)$/i, "");
    return `${mine.replace(/\b(adv|advantage|dis|disadvantage)\b/gi, "").trim()} contest vs ${who}`;
  }
  const target = clean
    .replace(/\b(vs\.?\s*)?(DC|AC)\s*\d+.*$/i, "")
    .replace(/\b(adv|advantage|dis|disadv|disadvantage)\b/gi, "")
    .trim();
  if (kind === "check") return `${target} check`;
  if (kind === "save") return `${target} saving throw`;
  return `${target.replace(/\s+(vs\.?|against|at)\s+/i, " on ")} attack`;
}

/** Turn names that have a codex entry into buttons that open it. */
function linkify(text: string, keyBase: string, links?: CodexLinks): ReactNode[] {
  if (!links?.pattern) return [text];
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of text.matchAll(links.pattern)) {
    const entry = links.byKey.get(m[0].toLowerCase());
    if (!entry) continue;
    const start = m.index ?? 0;
    if (start > last) out.push(text.slice(last, start));
    out.push(
      <button
        key={`${keyBase}-c${i++}`}
        type="button"
        className="codex-link"
        title={`${entry.name} (codex)`}
        onClick={(e) => links.onOpen(entry, e.currentTarget.getBoundingClientRect())}
      >
        {m[0]}
      </button>,
    );
    last = start + m[0].length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

function renderInline(text: string, keyBase: string, links?: CodexLinks): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    const start = m.index ?? 0;
    if (start > last) out.push(...linkify(text.slice(last, start), `${keyBase}-t${i}`, links));
    const key = `${keyBase}-${i++}`;
    const [whole, tag, bold, italic, quote] = m;
    if (tag) {
      const t = TAG_RE.exec(tag);
      if (t) {
        out.push(
          <span key={key} className={`tag-chip tag-${t[1].toLowerCase()}`}>
            🎲 {tagLabel(t[1].toLowerCase(), t[2])}
          </span>,
        );
      } else out.push(whole);
    } else if (bold) out.push(<strong key={key}>{linkify(bold.slice(2, -2), key, links)}</strong>);
    else if (italic) out.push(<em key={key}>{linkify(italic.slice(1, -1), key, links)}</em>);
    else if (quote) out.push(<span key={key} className="dialogue">{linkify(quote, key, links)}</span>);
    last = start + whole.length;
  }
  if (last < text.length) out.push(...linkify(text.slice(last), `${keyBase}-end`, links));
  return out;
}

export function Narration({ text, streaming, links }: { text: string; streaming?: boolean; links?: CodexLinks }) {
  // While streaming, also hide a half-written tag rather than flashing raw brackets.
  let shown = text.replace(HIDDEN_TAG_RE, "").replace(/[ \t]+\n/g, "\n");
  if (streaming) shown = shown.replace(/\[\[[^\]]*\]?$/, "");
  const paragraphs = shown.split(/\n{2,}/).filter((p) => p.trim());
  return (
    <div className="narration">
      {paragraphs.map((p, pi) => {
        const heading = /^#{1,4}\s+(.*)$/.exec(p.trim());
        if (heading) return <h4 key={pi}>{renderInline(heading[1], `h${pi}`, links)}</h4>;
        const lines = p.split("\n");
        return (
          <p key={pi}>
            {lines.map((line, li) => (
              <span key={li}>
                {li > 0 && <br />}
                {renderInline(line, `${pi}-${li}`, links)}
              </span>
            ))}
          </p>
        );
      })}
      {streaming && <span className="cursor" aria-hidden />}
    </div>
  );
}
