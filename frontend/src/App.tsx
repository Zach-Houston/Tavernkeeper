import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { CampaignPanel } from "./components/CampaignPanel";
import { CharacterPanel } from "./components/CharacterPanel";
import { CodexPanel } from "./components/CodexPanel";
import { ChatView } from "./components/ChatView";
import { NewCampaignDialog, SettingsDialog } from "./components/Dialogs";
import { ErrorBoundary } from "./components/ErrorBoundary";
import type { Campaign, CampaignSummary, Character, SheetActionBody, SheetActionResult, Status } from "./types";

const LAST_KEY = "aidnd.lastCampaign";

function readLast(): number | null {
  try {
    const v = localStorage.getItem(LAST_KEY);
    return v ? Number(v) : null;
  } catch {
    return null;
  }
}

function writeLast(id: number | null) {
  try {
    if (id == null) localStorage.removeItem(LAST_KEY);
    else localStorage.setItem(LAST_KEY, String(id));
  } catch {
    /* storage unavailable */
  }
}

export default function App() {
  const [status, setStatus] = useState<Status | null>(null);
  const [campaigns, setCampaigns] = useState<CampaignSummary[]>([]);
  const [current, setCurrent] = useState<Campaign | null>(null);
  const [tab, setTab] = useState<"character" | "codex" | "campaign">("character");
  const [dialog, setDialog] = useState<"new" | "settings" | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const [chatReload, setChatReload] = useState(0);
  const [turnBusy, setTurnBusy] = useState(false);
  const [sheetNotes, setSheetNotes] = useState<string[]>([]);

  useEffect(() => setSheetNotes([]), [current?.id]);

  const refreshStatus = useCallback(() => {
    api.status().then(setStatus).catch(() => setStatus(null));
  }, []);

  const refreshList = useCallback(async () => {
    const list = await api.campaigns();
    setCampaigns(list);
    return list;
  }, []);

  // The change stamp read just before a campaign is opened: the poll starts from it instead of refetching.
  const seedRev = useRef<{ id: number; rev: string } | null>(null);
  const open = useCallback(async (id: number) => {
    const rev = await api.revision(id).then((r) => r.revision, () => null);
    const c = await api.campaign(id);
    seedRev.current = rev ? { id, rev } : null;
    setCurrent(c);
    writeLast(id);
    setNavOpen(false);
  }, []);

  /** Delete any campaign; if it's the open one, switch to the next most recent. */
  const deleteCampaign = async (id: number) => {
    await api.deleteCampaign(id);
    const list = await refreshList();
    if (current?.id === id) {
      setCurrent(null);
      writeLast(null);
      if (list[0]) open(list[0].id);
    }
  };

  useEffect(() => {
    refreshStatus();
    const t = setInterval(refreshStatus, 15000);
    refreshList().then((list) => {
      const last = readLast();
      const pick = list.find((c) => c.id === last) ?? list[0];
      if (pick) open(pick.id);
    });
    return () => clearInterval(t);
  }, [refreshStatus, refreshList, open]);

  // Sheet writes (a pip click, a sheet action, an edit) run one at a time, and a quick edit is applied to
  // the character as the server has it now, so a click made right after a sheet action or a DM turn can't
  // save an old copy over the damage, slots or conditions that changed in between.
  const sheetQueue = useRef<Promise<unknown>>(Promise.resolve());
  const [sheetPending, setSheetPending] = useState(0);
  const writeGen = useRef(0); // bumped when a sheet write or a DM turn starts: a poll fetch that spans one is stale
  const enqueueSheet = <T,>(work: () => Promise<T>): Promise<T> => {
    writeGen.current += 1;
    setSheetPending((n) => n + 1);
    const run = sheetQueue.current.then(work, work);
    sheetQueue.current = run.catch(() => undefined).finally(() => setSheetPending((n) => n - 1));
    return run;
  };

  /** `base` is the character the edit was made from: only the fields that differ from it are written. */
  const saveCharacter = (character: Character, base?: Character) =>
    enqueueSheet(async () => {
      if (!current) return;
      let next = character;
      if (base) {
        const latest = (await api.campaign(current.id)).character;
        const changed = (Object.keys(character) as (keyof Character)[]).filter(
          (k) => JSON.stringify(character[k]) !== JSON.stringify(base[k]),
        );
        next = changed.reduce((acc, k) => ({ ...acc, [k]: character[k] }), latest);
      }
      const { notes, ...saved } = await api.updateCampaign(current.id, { character: next });
      setCurrent(saved);
      setSheetNotes(notes ?? []);
      refreshList();
    });

  /** Rests, hit dice and concentration from the sheet: the app does the rules and the chat gets a line. */
  const sheetAction = (body: SheetActionBody): Promise<SheetActionResult> =>
    enqueueSheet(async () => {
      if (!current) throw new Error("No campaign is open");
      const out = await api.sheetAction(current.id, body);
      if (out.ok) {
        setCurrent((c) => (c?.id === current.id ? { ...c, character: out.character } : c));
        setChatReload((n) => n + 1);
        refreshList();
      }
      return out;
    });

  /** Level-up from the Character tab: the app applies it, the chat gets a line, Rewind undoes it. */
  const levelUp = (mode: "apply" | "resolve", choices: Record<string, unknown>): Promise<SheetActionResult> =>
    enqueueSheet(async () => {
      if (!current) throw new Error("No campaign is open");
      const out = await api.levelUp(current.id, mode, choices);
      if (out.ok) {
        setCurrent((c) => (c?.id === current.id ? { ...c, character: out.character } : c));
        setChatReload((n) => n + 1);
        refreshList();
      }
      return out;
    });

  // A change made outside the app (a script through the API, another tab, a hand edit of the database) is
  // noticed by polling a cheap change stamp every few seconds while the tab is visible, and on window focus.
  // The campaign is refetched only when the stamp moved, and not while a DM turn or a sheet write is in
  // flight (that would show a copy older than what the app is about to save); the next poll catches up.
  const lastRev = useRef<{ id: number; rev: string } | null>(null);
  const idle = useRef(true);
  idle.current = !turnBusy && sheetPending === 0;
  useEffect(() => {
    writeGen.current += 1;
  }, [turnBusy]);
  const currentId = current?.id;
  useEffect(() => {
    lastRev.current = seedRev.current && seedRev.current.id === currentId ? seedRev.current : null;
    if (currentId == null) return;
    let stopped = false;
    let checking = false;
    const check = async () => {
      if (stopped || checking || document.visibilityState === "hidden") return;
      checking = true;
      try {
        const { revision } = await api.revision(currentId);
        const seen = lastRev.current;
        // With no stamp seen yet (open() could not read one) the first check refetches.
        if ((!seen || seen.id !== currentId || seen.rev !== revision) && idle.current) {
          const gen = writeGen.current;
          const fresh = await api.campaign(currentId);
          // a write or turn started (or finished) meanwhile, so this copy may be older than the app's: look again next time
          if (stopped || !idle.current || gen !== writeGen.current) return;
          lastRev.current = { id: currentId, rev: revision };
          setCurrent((c) => (c?.id === fresh.id && JSON.stringify(c) !== JSON.stringify(fresh) ? fresh : c));
          // an outside change (another tab, the API: a rewind, a regenerate) also moves the chat, not only the sheet
          if (seen && seen.id === currentId) setChatReload((n) => n + 1);
          refreshList().catch(() => undefined);
        }
      } catch {
        /* backend busy or offline: try again at the next tick */
      } finally {
        checking = false;
      }
    };
    void check();
    const t = setInterval(check, 4000);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      stopped = true;
      clearInterval(t);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [currentId, refreshList]);

  const ready = !!status?.ollama && !!status?.model_available;

  return (
    <div className={`app ${panelOpen ? "panel-open" : ""} ${navOpen ? "nav-open" : ""}`}>
      <aside className="nav">
        <div className="brand">
          <span className="brand-die">🎲</span> AI Dungeon Master
        </div>
        <button className="primary wide" onClick={() => setDialog("new")}>+ New campaign</button>
        <ul className="campaign-list">
          {campaigns.map((c) => (
            <li key={c.id}>
              <button className={current?.id === c.id ? "active" : ""} onClick={() => open(c.id)}>
                <strong>{c.name}</strong>
                <span>{c.character_summary}</span>
              </button>
            </li>
          ))}
          {campaigns.length === 0 && <li className="muted small pad">No campaigns yet.</li>}
        </ul>
        <div className="nav-foot">
          <div className={`status ${ready ? "ok" : "bad"}`}>
            <span className="dot" />
            {!status
              ? "Backend offline"
              : !status.ollama
                ? "Ollama not reachable"
                : !status.model_available
                  ? `${status.settings.model} not installed`
                  : status.settings.model}
          </div>
          <button className="link" onClick={() => setDialog("settings")} disabled={!status}>Settings</button>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <button className="link only-narrow" onClick={() => setNavOpen(!navOpen)}>☰</button>
          <h1>{current?.name ?? "No campaign selected"}</h1>
          {current && (
            <button className="link only-narrow" onClick={() => setPanelOpen(!panelOpen)}>
              {current.character.name} · {current.character.hp}/{current.character.max_hp} HP
            </button>
          )}
        </header>
        {current ? (
          <ErrorBoundary key={current.id} label="story view">
            <ChatView
              campaign={current}
              ready={ready}
              onActivity={async () => {
                refreshList();
                const fresh = await api.campaign(current.id);
                setCurrent((c) => (c?.id === fresh.id ? fresh : c));
              }}
              onCharacter={(character) => setCurrent((c) => (c ? { ...c, character } : c))}
              reloadKey={chatReload}
              onSheetAction={sheetAction}
              onBusy={setTurnBusy}
            />
          </ErrorBoundary>
        ) : (
          <div className="chat-empty">
            <h2>Welcome, Dungeon Delver</h2>
            <p>Create a campaign to begin. You build your hero first; the sample adventure offers its own to keep.</p>
            <button className="primary big" onClick={() => setDialog("new")}>Create a campaign</button>
          </div>
        )}
      </main>

      {current && (
        <aside className="panel">
          <div className="tabs">
            {(["character", "codex", "campaign"] as const).map((t) => (
              <button
                key={t}
                className={tab === t ? "active" : ""}
                onClick={async () => {
                  setTab(t);
                  if (t === "character") return;
                  // The codex and notebook update in the background after turns; fetch the latest.
                  const fresh = await api.campaign(current.id);
                  setCurrent((c) => (c?.id === fresh.id ? fresh : c));
                }}
              >
                {t.charAt(0).toUpperCase() + t.slice(1)}
              </button>
            ))}
            <button className="link only-narrow close" onClick={() => setPanelOpen(false)}>✕</button>
          </div>
          <div className="panel-body">
            <ErrorBoundary key={`${current.id}:${tab}`} label={`${tab} panel`}>
            {tab === "character" ? (
              <CharacterPanel campaignId={current.id} onLevelUp={levelUp} character={current.character} onSave={saveCharacter} onSheetAction={sheetAction} locked={sheetPending > 0} turnBusy={turnBusy} notes={sheetNotes} onDismissNotes={() => setSheetNotes([])} />
            ) : tab === "codex" ? (
              <CodexPanel
                name={current.character.name}
                codex={current.codex}
                onSave={async (codex) => setCurrent(await api.updateCampaign(current.id, { codex }))}
              />
            ) : (
              <CampaignPanel
                key={current.id}
                campaign={current}
                onChainChange={() => setChatReload((n) => n + 1)}
                onCondense={async () => {
                  const fresh = await api.condense(current.id);
                  setCurrent(fresh);
                  return fresh.chronicle_through !== current.chronicle_through;
                }}
                onAudit={async () => setCurrent(await api.audit(current.id))}
                onSave={async (fields) => {
                  setCurrent(await api.updateCampaign(current.id, fields));
                  refreshList();
                }}
                onDelete={async () => {
                  if (!confirm(`Delete "${current.name}" and its entire history? This can't be undone.`)) return;
                  await deleteCampaign(current.id);
                }}
              />
            )}
            </ErrorBoundary>
          </div>
        </aside>
      )}

      {dialog === "new" && (
        <NewCampaignDialog
          onClose={() => setDialog(null)}
          onCreated={async (c) => {
            await refreshList();
            setCurrent(c);
            writeLast(c.id);
            setDialog(null);
          }}
        />
      )}
      {dialog === "settings" && (
        <SettingsDialog
          status={status}
          campaigns={campaigns}
          currentId={current?.id ?? null}
          onDeleteCampaign={deleteCampaign}
          onClose={() => setDialog(null)}
          onSaved={refreshStatus}
        />
      )}
    </div>
  );
}
