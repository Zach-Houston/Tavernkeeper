import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, streamTurn } from "../api";
import type { Campaign, Character, ContextReport, Message, TurnEvent } from "../types";
import { ContextMeter } from "./ContextMeter";
import { Narration } from "./Narration";
import { RollCard } from "./RollCard";

const DICE = [4, 6, 8, 10, 12, 20, 100];

interface Props {
  campaign: Campaign;
  ready: boolean;
  onActivity: () => void;
  onCharacter: (c: Character) => void;
}

export function ChatView({ campaign, ready, onActivity, onCharacter }: Props) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [streaming, setStreaming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [memoryBusy, setMemoryBusy] = useState(false);
  const [context, setContext] = useState<ContextReport | null>(null);
  const [input, setInput] = useState("");
  const abortRef = useRef<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const load = useCallback(async () => {
    try {
      setMessages(await api.messages(campaign.id));
      api.context(campaign.id).then(setContext).catch(() => setContext(null));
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
    stickRef.current = true;
    load();
  }, [load]);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [messages, streaming]);

  const onScroll = () => {
    const el = scrollRef.current;
    if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  };

  const handleEvent = (e: TurnEvent) => {
    if (e.type === "dm_start") setStreaming("");
    else if (e.type === "token") setStreaming((s) => (s ?? "") + e.text);
    else if (e.type === "message") {
      if (e.message.role === "dm") setStreaming(null);
      setMessages((ms) => [...ms.filter((m) => m.id !== e.message.id), e.message]);
    } else if (e.type === "character") onCharacter(e.character);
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
    stickRef.current = true;
    try {
      await streamTurn(path, body, handleEvent, ctrl.signal);
    } catch (e) {
      if ((e as Error).name !== "AbortError") setError(String((e as Error).message));
    } finally {
      setBusy(false);
      setMemoryBusy(false);
      setStreaming(null);
      abortRef.current = null;
      await load();
      onActivity();
      inputRef.current?.focus();
      // The notebook, codex and sheet fixes finish in the background a few seconds later.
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

  const rewind = async (m: Message) => {
    if (busy) return;
    if (!confirm("Rewind the story to before this message? It and everything after it will be deleted.")) return;
    await api.rewind(campaign.id, m.id);
    if (m.role === "player") setInput(m.content);
    await load();
  };

  const lastDmId = [...messages].reverse().find((m) => m.role === "dm")?.id;
  const lastId = messages[messages.length - 1]?.id;

  return (
    <section className="chat">
      <div className="chat-scroll" ref={scrollRef} onScroll={onScroll}>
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
            <div key={m.id} className={`msg msg-${m.role}`}>
              {m.role === "dm" && <Narration text={m.content} />}
              {m.role === "dm" && !!m.data.changes?.length && (
                <div className="changes">
                  {m.data.changes.map((c, i) => (
                    <span key={i} className={`change change-${c.kind.replace(/\s+/g, "-")} ${c.ok ? "" : "failed"}`} title={c.ok ? "Applied to your sheet" : "Not applied"}>
                      {c.text}
                    </span>
                  ))}
                </div>
              )}
              {m.role === "player" && (
                <div className="player-bubble">
                  <div className="who">{campaign.character.name}</div>
                  {m.content}
                </div>
              )}
              {m.role === "roll" && <RollCard message={m} />}

              {m.role === "dm" && m.id === lastDmId && !busy && (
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
                  <button className="link" onClick={() => rewind(m)} title="Delete this and everything after it">
                    ⤺ Rewind here
                  </button>
                </div>
              )}
            </div>
          ))}

          {streaming !== null && (
            <div className="msg msg-dm">
              {streaming ? <Narration text={streaming} streaming /> : <div className="thinking">The DM is thinking…</div>}
            </div>
          )}
          {memoryBusy && <div className="memory-status">Updating the chronicle so the DM remembers earlier events…</div>}
          {error && <div className="error-banner">{error}</div>}
        </div>
      </div>

      <div className="composer">
        <ContextMeter report={context} />
        <div className="dice-tray">
          {DICE.map((d) => (
            <button key={d} className="die" onClick={() => freeRoll(`1d${d}`)} title={`Roll 1d${d}`}>
              d{d}
            </button>
          ))}
          <span className="hint">or type /roll 2d6+3</span>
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
                : `What does ${campaign.character.name} do?`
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
