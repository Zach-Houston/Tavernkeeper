import { useState } from "react";
import type { NextCard, NextOffers } from "../types";

interface Props {
  offers: Extract<NextOffers, { open: true }>;
  busy: boolean;
  /** Choose a card; `confirmJump` is the player's explicit OK for a card in a different world. */
  onChoose: (card: NextCard, confirmJump: boolean) => void;
  onDismiss: () => void;
  /** Ask the model for the hooks again after a failed call. */
  onRetryHooks?: () => void;
}

/** "What's next?" under the last narration: two or three ways on. Nothing switches until a card is chosen and confirmed. */
export function NextCards({ offers, busy, onChoose, onDismiss, onRetryHooks }: Props) {
  const [picked, setPicked] = useState<NextCard | null>(null);
  const why =
    offers.why === "ended" && offers.from
      ? `${offers.from} is complete`
      : offers.why === "left" && offers.from
        ? `You left ${offers.from}`
        : "Your story so far";
  const failed = !offers.hooked ? offers.hook_error || "" : "";
  const waiting = !offers.hooked && !failed;
  return (
    <div className="next-offers" aria-label="What's next?">
      <div className="next-head">
        <strong>What's next?</strong>
        <span className="small muted">
          {why} · your hero is level {offers.level} ·{" "}
          <button className="link" onClick={onDismiss} disabled={busy}>Not now</button>
        </span>
      </div>
      {failed && (
        <div className="small muted" role="status">
          Couldn't write a hook: {failed}. The cards still work.{" "}
          {onRetryHooks && <button className="link" onClick={onRetryHooks} disabled={busy}>Retry</button>}
        </div>
      )}
      <div className="next-cards">
        {offers.cards.map((c) => (
          <div key={c.id} className={`next-card${picked?.id === c.id ? " picked" : ""}`}>
            <h5>{c.kind === "return" ? `Return to ${c.title}` : c.title}</h5>
            {c.hook ? <div className="next-hook">“{c.hook}”</div> : waiting ? <div className="next-hook muted">The DM is thinking of a hook…</div> : null}
            <div className="next-tags">
              <span className={`next-world ${c.world}`}>{c.world === "jump" ? "World jump" : "Same world"}</span>
              {c.kind !== "road" && c.levels && <span className="next-fit" title={c.levels_est ? "Estimated: the adventure doesn't state its levels" : undefined}>levels {c.levels}{c.levels_est ? " (est.)" : ""}</span>}
              {c.kind !== "road" && c.level_unknown && <span className="next-fit" title="The adventure doesn't say which levels it is for">level not stated</span>}
              {c.entry != null && <span className="next-fit up" title="The chapters before it are treated as already dealt with">enter at ch. {c.entry}</span>}
              {c.side_quest && <span className="next-fit">side quest</span>}
            </div>
            <div className="small muted">
              {c.kind === "road"
                ? "The DM continues with its own story and your campaign's memory."
                : c.kind === "return"
                  ? "Picks up where you left off."
                  : `${c.chapters} chapter${c.chapters === 1 ? "" : "s"}${c.entry != null ? `. Chapters before ${c.entry} are summarized as already dealt with.` : "."}${c.side_quest ? " Short: the adventure in play waits for you." : ""}`}
            </div>
            <span className="sp" />
            <button
              className={c.kind === "road" ? "primary" : undefined}
              disabled={busy || !!c.disabled}
              title={c.disabled || undefined}
              onClick={() => (c.kind === "road" ? onChoose(c, false) : setPicked(c))}
            >
              {c.kind === "road" ? "Continue" : "Choose…"}
            </button>
          </div>
        ))}
      </div>
      {offers.hint && <div className="small muted">{offers.hint}</div>}
      {picked && (
        <div className="next-confirm">
          {picked.jump ? (
            <b>{picked.title} is set in a different world (a "world jump").</b>
          ) : (
            <b>Move on to {picked.title}?</b>
          )}{" "}
          {picked.jump
            ? "Your hero, items and gold come along; this world's places and NPCs stay behind and are kept in your chronicle."
            : "The DM will write a bridge from where the story stands."}
          <div className="next-confirm-row">
            <button className="primary" disabled={busy} onClick={() => { const c = picked; setPicked(null); onChoose(c, c.jump); }}>
              {picked.jump ? "Yes, jump" : "Yes, go on"}
            </button>
            <button disabled={busy} onClick={() => setPicked(null)}>Back</button>
          </div>
        </div>
      )}
    </div>
  );
}
