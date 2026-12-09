import { useEffect, useState } from "react";
import { api } from "../api";
import type { GuidebookOption, GuidebookSource } from "../types";

/** Shared pieces for guidebook options (races, subclasses, spells, feats from the player's own library). */

export const DM_TIP = "The app doesn't apply this option's rules; the DM rules on it.";

/** The book's initials ("WCA"); SRD options carry none. */
export function SourceTag({ source, title }: { source?: string; title?: string }) {
  if (!source) return null;
  return <span className="badge src" title={title ?? "From your guidebook"}>{source}</span>;
}

/** "DM adjudicates", with its tooltip on hover and keyboard focus (screen readers read the label). */
export function DmBadge() {
  return (
    <span className="badge dm" tabIndex={0} data-tip={DM_TIP} aria-label={`DM adjudicates: ${DM_TIP.charAt(0).toLowerCase()}${DM_TIP.slice(1)}`}>
      DM adjudicates
    </span>
  );
}

/** "all", "core" (SRD only) or a book's initials. */
export type SourceChoice = string;

export const matchesSource = (source: string | undefined, choice: SourceChoice) =>
  choice === "all" || (choice === "core" ? !source : source === choice);

/** The source filter row: only shown when a guidebook is indexed (`sources` is empty otherwise). */
export function SourceFilter({ sources, value, onChange }: { sources: { initials: string; title?: string }[]; value: SourceChoice; onChange: (v: SourceChoice) => void }) {
  if (!sources.length) return null;
  const chip = (id: string, label: string, title?: string) => (
    <button key={id} type="button" className={`link ${value === id ? "active" : ""}`} title={title} aria-pressed={value === id} onClick={() => onChange(id)}>{label}</button>
  );
  return (
    <div className="lu-filter src-filter" role="group" aria-label="Source">
      <span className="lu-chips">
        {chip("all", "All sources")}
        {chip("core", "Core only")}
        {sources.map((s) => chip(s.initials, s.initials, s.title))}
      </span>
    </div>
  );
}

/** A guidebook option as a card in a pick grid: name, tag, a short excerpt and the badge. */
export function LibraryPick({ option, selected, onPick, extra }: { option: GuidebookOption; selected: boolean; onPick: () => void; extra?: string }) {
  return (
    <button type="button" className={`pick ${selected ? "selected" : ""}`} aria-pressed={selected} onClick={onPick}>
      <div className="top"><strong>{option.name}</strong><SourceTag source={option.source} title={option.book} /></div>
      {(extra || option.summary) && <span>{extra ? `${extra}${option.summary ? " · " : ""}` : ""}{option.summary}</span>}
      <span><DmBadge /></span>
    </button>
  );
}

/** What the player reads under a chosen guidebook option. */
export function DmNotice() {
  return <div className="notice-banner small">This option is recorded on your sheet, but the app won't apply its rules. Tell the DM when it matters.</div>;
}

/** The guidebook sources and the options of the given kinds (none while no guidebook is indexed or lookup is off). */
export function useGuidebook(kinds: { kind: string; params?: Record<string, string | number> }[]) {
  const [sources, setSources] = useState<GuidebookSource[]>([]);
  const [options, setOptions] = useState<Record<string, GuidebookOption[]>>({});
  const key = JSON.stringify(kinds);
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const head = await api.guidebookOptions();
        if (!live || !head.enabled) return;
        const out: Record<string, GuidebookOption[]> = {};
        for (const k of kinds) out[k.kind] =(await api.guidebookOptions(k.kind, k.params)).options;
        if (!live) return;
        setSources(head.sources);
        setOptions(out);
      } catch {
        /* no library: the pickers stay SRD-only */
      }
    })();
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return { sources, options };
}
