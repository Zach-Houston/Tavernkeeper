import type { ContextReport } from "../types";

const KIND_LABEL: Record<string, string> = {
  stable: "Fixed (cached between turns)",
  snapshot: "State snapshot (cached until refreshed)",
  turn: "State updates since the snapshot",
  history: "Conversation",
  reserve: "Reserved",
};

const k = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n));

export function ContextMeter({ report }: { report: ContextReport | null }) {
  if (!report) return null;
  const { num_ctx, used, parts, last_reply } = report;
  const pct = (n: number) => `${Math.max(0, (n / num_ctx) * 100)}%`;
  const over = used > num_ctx;
  // Context sizes are powers of two (32768 is "32k"), so label them that way.
  const ctx = num_ctx % 1024 === 0 ? `${num_ctx / 1024}k` : k(num_ctx);

  let replyNote = "";
  if (last_reply?.prompt_eval_count) {
    const cached = last_reply.prompt_eval_cached_count ?? 0;
    const share = Math.round((cached / last_reply.prompt_eval_count) * 100);
    const secs = (last_reply.prompt_eval_duration ?? 0) / 1e9;
    replyNote = `last reply reused ${share}% of its prompt · read in ${secs.toFixed(1)}s`;
  }

  return (
    <div className={`meter ${over ? "over" : ""}`} tabIndex={0} aria-label="Context usage">
      <div className="meter-row">
        <span className="meter-label">
          Context {k(used)} / {ctx}
        </span>
        <div className="meter-bar">
          {parts.map((p, i) => (
            <div key={i} className={`meter-seg seg-${p.kind}`} style={{ width: pct(p.tokens) }} />
          ))}
        </div>
        {replyNote && <span className="meter-note">{replyNote}</span>}
      </div>
      <div className="meter-pop" role="tooltip">
        <table>
          <tbody>
            {parts.map((p, i) => (
              <tr key={i}>
                <td><span className={`meter-dot seg-${p.kind}`} />{p.label}</td>
                <td>{k(p.tokens)}</td>
              </tr>
            ))}
            <tr className="meter-total">
              <td>Total of {ctx} context</td>
              <td>{k(used)}</td>
            </tr>
          </tbody>
        </table>
        <p className="muted small">
          {Object.entries(KIND_LABEL).map(([kind, label]) => (
            <span key={kind} className="meter-legend"><span className={`meter-dot seg-${kind}`} />{label}</span>
          ))}
        </p>
        {report.older_messages > 0 && (
          <p className="muted small">
            {report.older_messages} older messages live in the chronicle
            {report.recalled > 0 ? `; ${report.recalled} recalled word for word for this turn` : ""}.
          </p>
        )}
      </div>
    </div>
  );
}
