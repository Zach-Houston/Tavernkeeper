import type { Message } from "../types";

export function RollCard({ message }: { message: Message }) {
  const d = message.data;
  if (d.kind === "sheet") {
    return (
      <div className="roll-card by-player sheet-card">
        {(d.changes ?? []).length === 0 && message.content}
        <div className="changes">
          {(d.changes ?? []).map((c, i) => {
            if (c.kind === "level up") {
              // "Name reaches level 3. Level 3: ... New: ..." -> the headline, then what was gained
              const cut = c.text.indexOf(". ");
              const head = cut < 0 ? c.text : c.text.slice(0, cut + 1);
              const rest = cut < 0 ? "" : c.text.slice(cut + 2);
              return (
                <div key={i} className={`levelup-line ${c.ok ? "" : "failed"}`}>
                  <strong>{head}</strong>
                  {rest && <p>{rest}</p>}
                </div>
              );
            }
            return <span key={i} className={`change ${c.ok ? "" : "failed"}`}>{c.text}</span>;
          })}
        </div>
      </div>
    );
  }
  if (!d.roll) return <div className="roll-card">{message.content}</div>;

  const byDm = d.by === "dm";
  const nat = d.natural;
  const natClass = nat === 20 ? "nat20" : nat === 1 ? "nat1" : "";

  let verdict: { text: string; good: boolean } | null = null;
  if (d.kind === "contest") {
    verdict = d.success === undefined
      ? { text: `Tie vs ${d.opponent} (${d.opponent_total})`, good: false }
      : { text: `${d.success ? "Win" : "Lose"} vs ${d.opponent} (${d.opponent_total})`, good: !!d.success };
  } else if (d.kind === "attack") {
    verdict = d.crit
      ? { text: "Critical hit!", good: true }
      : { text: d.success ? `Hit${d.ac != null ? ` vs AC ${d.ac}` : ""}` : `Miss${d.ac != null ? ` vs AC ${d.ac}` : ""}`, good: !!d.success };
  } else if (d.success !== undefined && d.dc != null) {
    verdict = { text: `${d.success ? "Success" : "Failure"} vs DC ${d.dc}`, good: d.success };
  }

  return (
    <div className={`roll-card ${byDm ? "by-dm" : "by-player"} ${natClass}`}>
      <div className="roll-main">
        <div className="roll-total" title={d.roll.breakdown}>
          {d.total}
        </div>
        <div className="roll-info">
          <div className="roll-label">
            {byDm && <span className="roll-who">DM</span>}
            {d.label}
            {d.mode && d.mode !== "normal" && <span className="roll-mode">{d.mode}</span>}
          </div>
          <div className="roll-breakdown">{d.roll.breakdown}</div>
        </div>
        {verdict && <div className={`roll-verdict ${verdict.good ? "good" : "bad"}`}>{verdict.text}</div>}
      </div>
      {d.damage && (
        <div className="roll-damage">
          <strong>{d.damage.total}</strong> {d.damage.type} damage
          <span className="roll-breakdown"> {d.damage.roll.breakdown}</span>
        </div>
      )}
      {d.kind === "contest" && d.opponent_roll && (
        <div className="roll-damage">
          {d.opponent}: <strong>{d.opponent_total}</strong>
          <span className="roll-breakdown"> {d.opponent_roll.breakdown}</span>
        </div>
      )}
      {d.combat_note && <div className="roll-note">{d.combat_note}</div>}
      {d.note && <div className="roll-note">{d.note}</div>}
    </div>
  );
}
