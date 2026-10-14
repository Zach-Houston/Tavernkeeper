import type { Message } from "../types";

export function RollCard({ message }: { message: Message }) {
  const d = message.data;
  if (!d.roll) return <div className="roll-card">{message.content}</div>;

  const byDm = d.by === "dm";
  const nat = d.natural;
  const natClass = nat === 20 ? "nat20" : nat === 1 ? "nat1" : "";

  let verdict: { text: string; good: boolean } | null = null;
  if (d.kind === "attack") {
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
      {d.note && <div className="roll-note">{d.note}</div>}
    </div>
  );
}
