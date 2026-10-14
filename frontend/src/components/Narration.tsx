import type { ReactNode } from "react";

const TAG_RE = /\[\[\s*(roll|check|save|attack)\b\s*([\s\S]*?)\]\]/i;
const SHEET_TAG_RE =
  /[ \t]*\[\[\s*(damage|heal|temp\s*hp|item|gold|condition|xp|level\s*up|set)\b[\s\S]*?\]\]/gi;
const INLINE_RE =
  /(\[\[[\s\S]*?\]\])|(\*\*[^*]+\*\*)|(\*[^*\n]+\*)|("[^"\n]{2,}"|“[^”\n]{2,}”)/g;

/** Hide the DC/AC from the player; they only see what they're rolling. */
function tagLabel(kind: string, body: string): string {
  const clean = body.replace(/\s+/g, " ").trim();
  if (kind === "roll") {
    const [, label] = clean.split("|");
    return (label ?? clean).trim();
  }
  const target = clean
    .replace(/\b(vs\.?\s*)?(DC|AC)\s*\d+.*$/i, "")
    .replace(/\b(adv|advantage|dis|disadv|disadvantage)\b/gi, "")
    .trim();
  if (kind === "check") return `${target} check`;
  if (kind === "save") return `${target} saving throw`;
  return `${target} attack`;
}

function renderInline(text: string, keyBase: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let i = 0;
  for (const m of text.matchAll(INLINE_RE)) {
    const start = m.index ?? 0;
    if (start > last) out.push(text.slice(last, start));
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
    } else if (bold) out.push(<strong key={key}>{bold.slice(2, -2)}</strong>);
    else if (italic) out.push(<em key={key}>{italic.slice(1, -1)}</em>);
    else if (quote) out.push(<span key={key} className="dialogue">{quote}</span>);
    last = start + whole.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Narration({ text, streaming }: { text: string; streaming?: boolean }) {
  // Sheet tags show as change chips under the message, not inline. While streaming, also
  // hide a half-written tag rather than flashing raw brackets.
  let shown = text.replace(SHEET_TAG_RE, "").replace(/[ \t]+\n/g, "\n");
  if (streaming) shown = shown.replace(/\[\[[^\]]*\]?$/, "");
  const paragraphs = shown.split(/\n{2,}/).filter((p) => p.trim());
  return (
    <div className="narration">
      {paragraphs.map((p, pi) => {
        const heading = /^#{1,4}\s+(.*)$/.exec(p.trim());
        if (heading) return <h4 key={pi}>{renderInline(heading[1], `h${pi}`)}</h4>;
        const lines = p.split("\n");
        return (
          <p key={pi}>
            {lines.map((line, li) => (
              <span key={li}>
                {li > 0 && <br />}
                {renderInline(line, `${pi}-${li}`)}
              </span>
            ))}
          </p>
        );
      })}
      {streaming && <span className="cursor" aria-hidden />}
    </div>
  );
}
