import { useEffect, useState, type ReactNode } from "react";
import { api } from "../api";
import type { Settings, Status, Template } from "../types";

function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={onClose}>
      <div className="modal" onMouseDown={(e) => e.stopPropagation()} role="dialog" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="link" onClick={onClose} aria-label="Close">✕</button>
        </div>
        {children}
      </div>
    </div>
  );
}

export function NewCampaignDialog({
  onClose,
  onCreate,
}: {
  onClose: () => void;
  onCreate: (templateId: string, name: string) => Promise<void>;
}) {
  const [templates, setTemplates] = useState<Template[]>([]);
  const [selected, setSelected] = useState<string>("");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.templates().then((ts) => {
      setTemplates(ts);
      setSelected(ts.find((t) => t.id !== "blank")?.id ?? ts[0]?.id ?? "blank");
    });
  }, []);

  return (
    <Modal title="New campaign" onClose={onClose}>
      <div className="templates">
        {templates.map((t) => (
          <button
            key={t.id}
            className={`template ${selected === t.id ? "selected" : ""}`}
            onClick={() => setSelected(t.id)}
          >
            <strong>{t.name}</strong>
            <span>{t.description}</span>
          </button>
        ))}
      </div>
      <label>
        Campaign name <small className="muted">(optional)</small>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder={templates.find((t) => t.id === selected)?.name} />
      </label>
      <div className="form-actions">
        <button onClick={onClose}>Cancel</button>
        <button
          className="primary"
          disabled={!selected || busy}
          onClick={async () => {
            setBusy(true);
            try {
              await onCreate(selected, name);
            } finally {
              setBusy(false);
            }
          }}
        >
          Create
        </button>
      </div>
    </Modal>
  );
}

export function SettingsDialog({
  status,
  onClose,
  onSaved,
}: {
  status: Status | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [s, setS] = useState<Settings | null>(status?.settings ?? null);
  const [error, setError] = useState<string | null>(null);
  if (!s) return null;
  const models = status?.models ?? [];

  return (
    <Modal title="Settings" onClose={onClose}>
      <label>
        Ollama URL
        <input value={s.ollama_url} onChange={(e) => setS({ ...s, ollama_url: e.target.value })} />
      </label>
      <label>
        Model
        {models.length ? (
          <select value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })}>
            {!models.includes(s.model) && <option value={s.model}>{s.model} (not installed)</option>}
            {models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        ) : (
          <input value={s.model} onChange={(e) => setS({ ...s, model: e.target.value })} />
        )}
      </label>
      <label>
        Temperature: {s.temperature.toFixed(2)}
        <small className="muted">Higher is more creative, lower is more consistent.</small>
        <input type="range" min={0} max={1.5} step={0.05} value={s.temperature} onChange={(e) => setS({ ...s, temperature: parseFloat(e.target.value) })} />
      </label>
      <label>
        Context window (tokens)
        <small className="muted">How much of the campaign the model can see at once. Larger uses more VRAM.</small>
        <select value={s.num_ctx} onChange={(e) => setS({ ...s, num_ctx: parseInt(e.target.value, 10) })}>
          {[8192, 16384, 32768, 65536, 131072].map((n) => <option key={n} value={n}>{n.toLocaleString()}</option>)}
        </select>
      </label>
      <label className="check">
        <input type="checkbox" checked={s.think} onChange={(e) => setS({ ...s, think: e.target.checked })} />
        Let the model think before answering (slower, sometimes smarter)
      </label>
      <label className="check">
        <input type="checkbox" checked={s.bookkeeper} onChange={(e) => setS({ ...s, bookkeeper: e.target.checked })} />
        Bookkeeper: after each turn, catch item and gold changes the DM forgot to tag (a few seconds)
      </label>
      {error && <div className="error-banner">{error}</div>}
      <div className="form-actions">
        <button onClick={onClose}>Cancel</button>
        <button
          className="primary"
          onClick={async () => {
            try {
              await api.saveSettings(s);
              onSaved();
              onClose();
            } catch (e) {
              setError(String((e as Error).message));
            }
          }}
        >
          Save
        </button>
      </div>
    </Modal>
  );
}
