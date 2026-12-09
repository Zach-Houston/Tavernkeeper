import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, streamTurn } from "../api";
import { codexHistory, codexIndex, CODEX_SECTIONS, type CodexEntry } from "../codex";
import { CodexFacts } from "./CodexPanel";
import type { Campaign, Character, CombatState, ContextReport, Layout, Message, NextCard, NextOffers, TurnEvent } from "../types";
import { ContextMeter } from "./ContextMeter";
import { MapPanel } from "./MapPanel";
import { NextCards } from "./NextCards";
import { Narration, type CodexLinks } from "./Narration";
import { RollCard } from "./RollCard";
import { StatusStrip, type SheetRunner } from "./Resources";
import { CombatTracker, SceneCard } from "./WorldBar";

const DICE = [4, 6, 8, 10, 12, 20, 100];
const LOOK_PREFIX = "[Look] ";
const MAX_LOOK_CHARS = 160;

interface Props {
  campaign: Campaign;
  ready: boolean;
  onActivity: () => void;
  onCharacter: (c: Character) => void;
  /** Bumped when something outside the chat added a message (a rest from the sheet). */
  reloadKey: number;
  onSheetAction: SheetRunner;
  /** Told whenever a DM turn starts or ends, so the sheet can hold changes that would collide with it. */
  onBusy?: (busy: boolean) => void;
}

interface Popover {
  entry: CodexEntry;
  x: number;
  y: number;
}

/** The player line the app adds when a "What's next?" card is chosen. */
const isChoice = (m: Message) => (m.data.kind as string | undefined) === "adventure_choice";

/** The map notes the engine writes on a message (a move, a foe marked down, "no room on the map"): on DM and roll messages alike. */
function mapNoteChips(m: Message) {
  return (m.data.map_notes ?? []).map((n, i) => (
    <span key={`m${i}`} className={`change change-map ${n.ok ? "" : "failed"}`} title={n.ok ? "Map" : "Refused: nothing changed on the map"}>{n.text}</span>
  ));
}

export function ChatView({ campaign, ready, onActivity, onCharacter, reloadKey, onSheetAction, onBusy }: Props) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [streaming, setStreaming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    onBusy?.(busy);
    return () => onBusy?.(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);
  const [error, setError] = useState<string | null>(null);
  const [memoryBusy, setMemoryBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [context, setContext] = useState<ContextReport | null>(null);
  const [combat, setCombat] = useState<CombatState | null>(campaign.combat);
  const [input, setInput] = useState("");
  const [look, setLook] = useState<{ text: string; x: number; y: number } | null>(null);
  const [popover, setPopover] = useState<Popover | null>(null);
  const [offers, setOffers] = useState<NextOffers | null>(null);
  const hookingRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => setCombat(campaign.combat), [campaign.combat]);

  // The map: redrawn from the campaign record and from the turn's {"type": "map"} event. The layout as it was when the
  // player sent a message is kept, so after the DM's turn the tokens that moved show a ghost until the next message.
  const [layout, setLayout] = useState<Layout | null>(campaign.layout ?? null);
  const [mapBefore, setMapBefore] = useState<Layout | null>(null);
  const layoutRef = useRef<Layout | null>(layout);
  const turnStartLayout = useRef<Layout | null>(null);
  layoutRef.current = layout;
  useEffect(() => setLayout(campaign.layout ?? null), [campaign.layout]);

  const codex = useMemo(() => codexIndex(campaign.codex || ""), [campaign.codex]);
  const links: CodexLinks = useMemo(
    () => ({
      ...codex,
      onOpen: (entry, rect) => {
        setLook(null);
        setPopover({ entry, x: rect.left, y: rect.bottom + 6 });
      },
    }),
    [codex],
  );

  const load = useCallback(async () => {
    try {
      setMessages(await api.messages(campaign.id));
      api.context(campaign.id).then(setContext).catch(() => setContext(null));
      // the open "What's next?" cards (a campaign with no library never has any); their hooks are written once
      api.nextOffers(campaign.id).then(async (o) => {
        setOffers(o);
        if (o.open && !o.hooked && !o.hook_error && !hookingRef.current) {
          hookingRef.current = true;
          try {
            setOffers(await api.makeNextOffers(campaign.id, false));
          } finally {
            hookingRef.current = false;
          }
        }
      }).catch(() => setOffers(null));
    } catch (e) {
      setError(String((e as Error).message));
    }
  }, [campaign.id]);

  useEffect(() => {
    abortRef.current?.abort();
    setMessages([]);
    setStreaming(null);
    setError(null);
    setBusy(false);
    setStatus("");
    setPopover(null);
    setOffers(null);
    stickRef.current = true;
    load();
  }, [load]);

  useEffect(() => {
    if (reloadKey) void load();
  }, [reloadKey, load]);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [messages, streaming, status]);

  useEffect(() => {
    if (!popover) return;
    const close = (e: KeyboardEvent) => e.key === "Escape" && setPopover(null);
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [popover]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    setLook(null);
    setPopover(null);
  };

  /** Selecting text in the narration offers a "Look closer" button at the selection. */
  const onSelect = () => {
    const sel = window.getSelection();
    const text = sel?.toString().replace(/\s+/g, " ").trim() ?? "";
    if (!sel || sel.rangeCount === 0 || text.length < 2 || text.length > MAX_LOOK_CHARS) {
      setLook(null);
      return;
    }
    const node = sel.anchorNode instanceof Element ? sel.anchorNode : sel.anchorNode?.parentElement;
    if (!node?.closest(".narration")) {
      setLook(null);
      return;
    }
    const rect = sel.getRangeAt(0).getBoundingClientRect();
    setLook({ text, x: rect.left + rect.width / 2, y: rect.top });
  };

  const handleEvent = (e: TurnEvent) => {
    if (e.type === "dm_start") setStreaming("");
    else if (e.type === "token") setStreaming((s) => (s ?? "") + e.text);
    else if (e.type === "message") {
      if (e.message.role === "dm") setStreaming(null);
      setMessages((ms) =>
        ms.some((m) => m.id === e.message.id)
          ? ms.map((m) => (m.id === e.message.id ? e.message : m))
          : [...ms, e.message],
      );
    } else if (e.type === "character") onCharacter(e.character);
    else if (e.type === "combat") setCombat(e.combat);
    else if (e.type === "map") setLayout(e.map);
    else if (e.type === "status") setStatus(e.text);
    else if (e.type === "memory") {
      setMemoryBusy(e.status === "working");
      if (e.status === "error" && e.error) setError(e.error);
    } else if (e.type === "error") setError(e.error);
  };

  const run = async (path: string, body: unknown) => {
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setBusy(true);
    setError(null);
    setLook(null);
    setPopover(null);
    stickRef.current = true;
    turnStartLayout.current = path.endsWith("/regenerate") ? null : layoutRef.current;
    setMapBefore(null);
    try {
      await streamTurn(path, body, handleEvent, ctrl.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(String((e as Error).message));
    } finally {
      setBusy(false);
      setMemoryBusy(false);
      setStatus("");
      setStreaming(null);
      abortRef.current = null;
      setMapBefore(turnStartLayout.current);
      await load();
      onActivity();
      inputRef.current?.focus();
      // The notebook, codex, scene and sheet fixes finish in the background a few seconds later.
      api.settled(campaign.id).then(() => {
        load();
        onActivity();
      }).catch(() => {});
    }
  };

  const freeRoll = async (expression: string) => {
    setError(null);
    try {
      const msg = await api.roll(campaign.id, expression);
      stickRef.current = true;
      setMessages((ms) => [...ms, msg]);
    } catch (e) {
      setError(String((e as Error).message));
    }
  };

  const send = () => {
    const text = input.trim();
    if (!text || busy) return;
    const roll = /^\/r(?:oll)?\s+(.+)$/i.exec(text);
    setInput("");
    if (roll) freeRoll(roll[1]);
    else run(`/campaigns/${campaign.id}/turn`, { text });
  };

  const lookCloser = (text: string) => {
    window.getSelection()?.removeAllRanges();
    setLook(null);
    if (!busy) run(`/campaigns/${campaign.id}/turn`, { text: `${LOOK_PREFIX}${text}` });
  };

  const rewind = async (m: Message) => {
    if (busy) return;
    if (!confirm("Rewind the story to before this message? It and everything after it will be deleted.")) return;
    await api.rewind(campaign.id, m.id);
    setMapBefore(null);
    if (m.role === "player") setInput(m.content.startsWith(LOOK_PREFIX) || isChoice(m) ? "" : m.content);
    await load();
    onActivity();
  };

  const chooseCard = (card: NextCard, confirmJump: boolean) => {
    if (busy) return;
    setOffers(null);
    run(`/campaigns/${campaign.id}/adventure/choose`, { card: card.id, confirm_jump: confirmJump });
  };

  const retryHooks = async () => {
    if (hookingRef.current) return;
    hookingRef.current = true;
    try {
      setOffers(await api.makeNextOffers(campaign.id, false, { retry: true }));
    } catch (e) {
      setError(String((e as Error).message));
    } finally {
      hookingRef.current = false;
    }
  };

  const dismissOffers = async () => {
    const before = offers;
    try {
      await api.dismissNextOffers(campaign.id);
      setOffers({ open: false, lookup_allowed: true, reason: "" });     // hidden only once the dismiss went through
    } catch (e) {
      setOffers(before);
      setError(String((e as Error).message));
    }
  };

  const lastDmId = [...messages].reverse().find((m) => m.role === "dm")?.id;
  const lastId = messages[messages.length - 1]?.id;
  const lastChoiceId = [...messages].reverse().find(isChoice)?.id;
  const name = campaign.character.name;

  const playerText = (m: Message) =>
    isChoice(m) ? (
      <span className="look-line">➜ Moves on: {m.data.card_kind === "road" ? "The road goes on" : m.id === lastChoiceId && campaign.adventure?.title ? campaign.adventure.title : "the chosen adventure"}</span>
    ) : m.content.startsWith(LOOK_PREFIX) ? (
      <span className="look-line">🔍 Takes a closer look at “{m.content.slice(LOOK_PREFIX.length)}”</span>
    ) : (
      m.content
    );

  return (
    <section className="chat">
      <div className="world-bar">
        <SceneCard atlas={campaign.atlas || ""} />
        <StatusStrip c={campaign.character} run={onSheetAction} />
        <CombatTracker combat={combat} hero={name} heroHp={campaign.character.hp} heroMaxHp={campaign.character.max_hp} />
        <MapPanel layout={layout} before={mapBefore} combat={combat} character={campaign.character} />
      </div>
      <div className="chat-scroll" ref={scrollRef} onScroll={onScroll} onMouseUp={onSelect} onKeyUp={onSelect}>
        <div className="chat-inner">
          {messages.length === 0 && streaming === null && (
            <div className="chat-empty">
              <h2>{campaign.name}</h2>
              {campaign.description && <p>{campaign.description}</p>}
              <button
                className="primary big"
                disabled={busy || !ready}
                onClick={() => run(`/campaigns/${campaign.id}/turn`, {})}
              >
                Begin the adventure
              </button>
              {!ready && <p className="muted">Waiting for Ollama and the selected model…</p>}
            </div>
          )}

          {messages.map((m) => (
            <div key={m.id} className={`msg msg-${m.role}${m.data.referee ? " msg-referee" : ""}`}>
              {m.role === "dm" && m.data.referee && (
                <div className="referee-card">
                  <span className="referee-die" aria-hidden>🎲</span>
                  <div>
                    <div className="referee-title">Roll for it</div>
                    <div className="referee-reason">
                      {m.data.referee.reason || "That calls for a roll"}:{" "}
                      {m.data.referee.kind === "contest"
                        ? `${m.data.referee.skill} contest vs ${m.data.referee.opponent}`
                        : m.data.referee.kind === "attack"
                          ? `${m.data.referee.weapon ?? "attack"} attack on ${m.data.referee.opponent}`
                          : `${m.data.referee.skill} check`}
                    </div>
                  </div>
                </div>
              )}
              {m.role === "dm" && !m.data.referee && <Narration text={m.content} links={links} />}
              {m.role === "dm" && m.data.agency && (
                <div className={`agency-note ${m.data.agency.revised ? "" : "warn"}`}>
                  {m.data.agency.revised ? (
                    <details>
                      <summary>Rewritten: the DM had decided something for {name}.</summary>
                      <div className="small">Removed: {m.data.agency.quotes.map((q) => `“${q}”`).join(" ")}</div>
                    </details>
                  ) : (
                    <>The DM may have decided something for {name}: {m.data.agency.quotes.map((q) => `“${q}”`).join(" ")} Regenerate if you disagree.</>
                  )}
                </div>
              )}
              {m.role === "dm" && (!!m.data.changes?.some((c) => !c.duplicate) || !!m.data.combat_notes?.length || !!m.data.map_notes?.length) && (
                <div className="changes">
                  {(m.data.changes ?? []).filter((c) => !c.duplicate).map((c, i) => (
                    <span key={i} className={`change change-${c.kind.replace(/\s+/g, "-")} ${c.ok ? "" : "failed"}`} title={c.ok ? "Applied to your sheet" : "Not applied"}>
                      {c.text}
                    </span>
                  ))}
                  {(m.data.combat_notes ?? []).map((n, i) => (
                    <span key={`c${i}`} className="change change-combat" title="Combat tracker">{n}</span>
                  ))}
                  {mapNoteChips(m)}
                </div>
              )}
              {m.role === "player" && (
                <div className="player-bubble">
                  <div className="who">{name}</div>
                  {playerText(m)}
                </div>
              )}
              {m.role === "roll" && <RollCard message={m} />}
              {m.role === "roll" && !!m.data.map_notes?.length && <div className="changes">{mapNoteChips(m)}</div>}

              {(m.role === "dm" ? m.id === lastDmId : m.id === lastId && m.data.kind === "sheet") && !busy && (
                <div className="requests">
                  {(m.data.requests ?? []).map((r, i) =>
                    r.resolved ? null : (
                      <button
                        key={i}
                        className="roll-request"
                        onClick={() =>
                          run(`/campaigns/${campaign.id}/turn`, {
                            resolve: { message_id: m.id, index: i },
                          })
                        }
                      >
                        🎲 Roll {r.button}
                      </button>
                    ),
                  )}
                </div>
              )}

              {m.id === campaign.chronicle_through && (
                <div className="chronicle-divider" title="The DM now remembers everything above through the chronicle on the Campaign tab">
                  Everything above is condensed into the chronicle
                </div>
              )}

              {!busy && (
                <div className="msg-actions">
                  {m.id === lastId && m.role === "dm" && (
                    <button
                      className="link"
                      onClick={() => run(`/campaigns/${campaign.id}/regenerate`, {})}
                      title="Discard this response and have the DM try again"
                    >
                      ↻ Regenerate
                    </button>
                  )}
                  {m.id === lastId && m.role === "player" && (
                    <button
                      className="link"
                      onClick={() => run(`/campaigns/${campaign.id}/regenerate`, {})}
                      title="The DM never answered this (the model may have been unreachable): ask again"
                    >
                      ↻ Ask the DM again
                    </button>
                  )}
                  <button className="link" onClick={() => rewind(m)} title="Delete this and everything after it">
                    ⤺ Rewind here
                  </button>
                </div>
              )}
            </div>
          ))}

          {!busy && streaming === null && offers?.open && (
            <NextCards offers={offers} busy={busy} onChoose={chooseCard} onDismiss={dismissOffers} onRetryHooks={retryHooks} />
          )}

          {streaming !== null && (
            <div className="msg msg-dm">
              {streaming ? (
                <Narration text={streaming} streaming links={links} />
              ) : (
                <div className="thinking">{status || "The DM is thinking…"}</div>
              )}
            </div>
          )}
          {status && streaming === null && busy && <div className="memory-status">{status}</div>}
          {memoryBusy && <div className="memory-status">Updating the chronicle so the DM remembers earlier events…</div>}
          {error && <div className="error-banner">{error}</div>}
        </div>
      </div>

      {look && !busy && (
        <button
          className="look-closer"
          style={{ left: look.x, top: look.y }}
          onMouseDown={(e) => e.preventDefault()}
          onClick={() => lookCloser(look.text)}
          title={`Have ${name} take a closer look at this`}
        >
          🔍 Look closer
        </button>
      )}

      {popover && (
        <>
          <div className="popover-backdrop" onMouseDown={() => setPopover(null)} />
          <div
            className="codex-popover"
            role="dialog"
            aria-label={popover.entry.name}
            style={{ left: Math.min(popover.x, window.innerWidth - 340), top: Math.min(popover.y, window.innerHeight - 300) }}
          >
            <div className="codex-popover-head">
              <span className="muted small">
                {CODEX_SECTIONS.find((s) => s.key === popover.entry.section)?.title ?? "Codex"}
              </span>
              <button className="link" onClick={() => setPopover(null)} aria-label="Close">✕</button>
            </div>
            <strong>{popover.entry.name}</strong>
            {popover.entry.summary && <p>{popover.entry.summary}</p>}
            <CodexFacts facts={codexHistory(popover.entry).slice(-2)} />
            {codexHistory(popover.entry).length > 2 && (
              <small className="muted">and {codexHistory(popover.entry).length - 2} earlier, in the codex tab</small>
            )}
            <button
              className="link align-start"
              onClick={() => {
                const entry = popover.entry;
                setPopover(null);
                lookCloser(entry.name);
              }}
              disabled={busy}
            >
              🔍 Look closer
            </button>
          </div>
        </>
      )}

      <div className="composer">
        <ContextMeter report={context} />
        <div className="dice-tray">
          {DICE.map((d) => (
            <button key={d} className="die" onClick={() => freeRoll(`1d${d}`)} title={`Roll 1d${d}`}>
              d{d}
            </button>
          ))}
          <span className="hint">or type /roll 2d6+3 · select text in the story to look closer</span>
        </div>
        <div className="composer-row">
          <textarea
            ref={inputRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
            placeholder={
              messages.length === 0
                ? "Begin the adventure above, or describe your first move…"
                : `What does ${name} do?`
            }
            rows={2}
            disabled={!ready && messages.length === 0}
          />
          {busy ? (
            <button className="danger" onClick={() => abortRef.current?.abort()}>
              Stop
            </button>
          ) : (
            <button className="primary" onClick={send} disabled={!input.trim() || !ready}>
              Send
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
