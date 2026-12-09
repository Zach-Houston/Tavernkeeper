import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Character, CombatState, Layout, MapArea, MapExit, MapToken } from "../types";

const KEY = "aidnd.mapOpen";
const FEET = 5;
const GOLD = "#d4a94f";
const GOLD_HI = "#e8c06a";
const RED = "#d0604f";
const BLUE = "#8c9bb5";
const DIM = "#a89a85";
const INK = "#14110e";

function readOpen(): boolean {
  try {
    return localStorage.getItem(KEY) !== "0";
  } catch {
    return true;
  }
}

function writeOpen(open: boolean) {
  try {
    localStorage.setItem(KEY, open ? "1" : "0");
  } catch {
    /* storage unavailable */
  }
}

export function isEmptyLayout(l?: Layout | null): boolean {
  return !l || !(l.areas?.length || l.exits?.length || l.features?.length || l.tokens?.length);
}

const size = (t: { size?: number }) => t.size || 1;

/** Column letters A..Z, AA.. so the DM's "the goblin at F3" and the map agree. */
export function colName(x: number): string {
  let n = x + 1;
  let s = "";
  while (n > 0) {
    s = String.fromCharCode(65 + ((n - 1) % 26)) + s;
    n = Math.floor((n - 1) / 26);
  }
  return s;
}

export const squareName = (x: number, y: number) => `${colName(x)}${y + 1}`;

/** Feet between the nearest squares of two tokens (every square 5 ft, diagonals included). */
export function distanceFt(a: MapToken, b: MapToken): number {
  const sa = size(a);
  const sb = size(b);
  const dx = Math.max(a.x - (b.x + sb - 1), b.x - (a.x + sa - 1), 0);
  const dy = Math.max(a.y - (b.y + sb - 1), b.y - (a.y + sa - 1), 0);
  return Math.max(dx, dy) * FEET;
}

function exitDistanceFt(hero: MapToken, e: MapExit): number {
  return distanceFt(hero, { id: "", name: "", kind: "object", x: e.x, y: e.y });
}

/** Short letters for a token: "Goblin 2" -> G2, "Brenna the innkeeper" -> BT... first letters of the first two words. */
export function tokenLabel(t: MapToken): string {
  const words = t.name.trim().split(/\s+/).filter(Boolean);
  const num = /^\d+$/.test(words[words.length - 1] ?? "") ? words.pop()! : "";
  if (!words.length) return num || "?";
  if (words.length === 1) return (size(t) > 1 ? words[0].slice(0, 4) : words[0].slice(0, 1)).toUpperCase() + num;
  return (words[0][0] + (words[1][0] ?? "")).toUpperCase().slice(0, num ? 1 : 2) + num;
}

/** Labels that are unique within the map: initials first, then more letters of the distinguishing (last) word, then a letter suffix. */
export function uniqueLabels(tokens: MapToken[], heroId?: string): Map<string, string> {
  const out = new Map<string, string>();
  const used = new Set<string>();
  const parts = (t: MapToken) => {
    const words = t.name.trim().split(/\s+/).filter(Boolean);
    const num = /^\d+$/.test(words[words.length - 1] ?? "") ? words.pop()! : "";
    return { words, num };
  };
  const cap = (x: string) => x.charAt(0).toUpperCase() + x.slice(1).toLowerCase();
  const levels: ((t: MapToken) => string)[] = [
    tokenLabel,
    (t) => {
      const { words, num } = parts(t);
      return words.length ? cap(words[words.length - 1].slice(0, 2)) + num : tokenLabel(t);
    },
    (t) => {
      const { words, num } = parts(t);
      return words.length ? words[0][0].toUpperCase() + cap(words[words.length - 1].slice(0, 2)) + num : tokenLabel(t);
    },
    (t) => {
      const { words, num } = parts(t);
      return words.length ? cap(words[words.length - 1].slice(0, 4)) + num : tokenLabel(t);
    },
  ];
  const hero = tokens.find((t) => t.id === heroId);
  if (hero) {
    out.set(hero.id, tokenLabel(hero).slice(0, 1));
    used.add(out.get(hero.id)!);
  }
  let pending = tokens.filter((t) => t.id !== hero?.id);
  for (const level of levels) {
    const groups = new Map<string, MapToken[]>();
    for (const t of pending) {
      const l = level(t);
      groups.set(l, [...(groups.get(l) ?? []), t]);
    }
    const next: MapToken[] = [];
    for (const [l, g] of groups) {
      if (g.length === 1 && !used.has(l)) {
        out.set(g[0].id, l);
        used.add(l);
      } else next.push(...g);
    }
    pending = next;
  }
  for (const t of pending) {
    const base = tokenLabel(t);
    let n = 0;
    let l = base;
    while (used.has(l)) l = base + String.fromCharCode(97 + (n++ % 26)) + (n > 26 ? Math.floor(n / 26) : "");
    out.set(t.id, l);
    used.add(l);
  }
  return out;
}

type Edge = "N" | "S" | "E" | "W";

function inArea(a: MapArea | undefined, x: number, y: number) {
  return !!a && x >= a.x && x < a.x + a.w && y >= a.y && y < a.y + a.h;
}

/** Which wall of its `from` area an exit sits on (the one facing its destination when that is on the map). */
export function exitEdge(e: MapExit, layout: Layout): Edge {
  const from = layout.areas.find((a) => a.id === e.from);
  const to = layout.areas.find((a) => a.id === e.to);
  const candidates: [Edge, number, number][] = [
    ["N", e.x, e.y - 1],
    ["S", e.x, e.y + 1],
    ["W", e.x - 1, e.y],
    ["E", e.x + 1, e.y],
  ];
  const onWall = candidates.filter(([, x, y]) => !inArea(from, x, y));
  const pool = onWall.length ? onWall : candidates;
  const facing = to ? pool.find(([, x, y]) => inArea(to, x, y)) : pool.find(([, x, y]) => !layout.areas.some((a) => inArea(a, x, y)));
  return (facing ?? pool[0])[0];
}

function exitDestination(e: MapExit, layout: Layout): string {
  return layout.areas.find((a) => a.id === e.to)?.name || e.to_name || "off the map";
}

function heroOf(layout: Layout): MapToken | undefined {
  return layout.tokens.find((t) => t.id === layout.hero) ?? layout.tokens.find((t) => t.kind === "hero");
}

/** True when `now` is a different place from `before` (another layout name, or no area in common): nothing carries over. */
export function placeChanged(before: Layout | null | undefined, now: Layout): boolean {
  if (!before || isEmptyLayout(before) || isEmptyLayout(now)) return false;
  if ((before.name || "") !== (now.name || "")) return true;
  return before.areas.length > 0 && now.areas.length > 0 && !before.areas.some((a) => now.areas.some((b) => b.id === a.id));
}

/** What changed between the layout at the start of a turn and now, as short chips for the header. */
export function describeChanges(before: Layout | null, now: Layout): string[] {
  if (!before || isEmptyLayout(before)) return [];
  if (placeChanged(before, now)) return [`New place: ${now.name || "somewhere new"}`];
  const out: string[] = [];
  for (const t of now.tokens) {
    const old = before.tokens.find((o) => o.id === t.id);
    if (!old) {
      if (t.kind !== "hero") out.push(`${t.name} appeared`);
      continue;
    }
    if (t.down && !old.down) out.push(`${t.name} went down`);
    else if (old.x !== t.x || old.y !== t.y) {
      const ft = Math.max(Math.abs(old.x - t.x), Math.abs(old.y - t.y)) * FEET;
      out.push(`${t.name} moved ${ft} ft`);
    }
  }
  for (const o of before.tokens) {
    if (!now.tokens.some((t) => t.id === o.id) && o.kind !== "hero") out.push(`${o.name} left the map`);
  }
  for (const e of now.exits) {
    const old = before.exits.find((o) => o.id === e.id);
    if (!old) out.push(`${e.name} appeared`);
    else if (old.state !== e.state) out.push(`${e.name} ${e.state === "open" ? "opened" : e.state === "locked" ? "locked" : "closed"}`);
  }
  return out;
}

/** The longest range from an attack's notes ("thrown 20/60 ft.", "range 150/600") that covers `ft`. */
function rangeHint(character: Character | undefined, ft: number): string {
  if (ft <= FEET) return "in melee reach";
  const best = (character?.attacks ?? [])
    .map((a) => {
      const m = /(\d+)\s*\/\s*(\d+)/.exec(a.notes || "");
      return m ? { name: a.name, short: Number(m[1]), long: Number(m[2]) } : null;
    })
    .filter((r): r is { name: string; short: number; long: number } => !!r);
  const inShort = best.find((r) => ft <= r.short);
  if (inShort) return `in ${inShort.name.toLowerCase()} range`;
  const inLong = best.find((r) => ft <= r.long);
  return inLong ? `at long range for ${inLong.name.toLowerCase()} (disadvantage)` : "";
}

interface Props {
  layout: Layout | null | undefined;
  /** The layout when the player's last message was sent: tokens that moved since then show a ghost. */
  before: Layout | null;
  combat: CombatState | null;
  character: Character;
}

type Pick = { kind: "token" | "exit"; id: string } | null;

export function MapPanel({ layout: layoutIn, before, combat, character }: Props) {
  const [open, setOpen] = useState(readOpen);
  const [pick, setPick] = useState<Pick>(null);
  const [tall, setTall] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);
  const [boxW, setBoxW] = useState(560);

  const layout = layoutIn ?? null;
  const empty = isEmptyLayout(layout);

  useLayoutEffect(() => {
    const el = boxRef.current;
    if (!el) return;
    setBoxW(el.clientWidth || 560);
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => setBoxW(el.clientWidth || 560));
    ro.observe(el);
    return () => ro.disconnect();
  }, [open, empty]);

  const hero = layout ? heroOf(layout) : undefined;
  const heroArea = layout?.areas.find((a) => inArea(a, hero?.x ?? -1, hero?.y ?? -1));

  const g = useMemo(() => {
    if (!layout || empty) return null;
    const xs: number[] = [];
    const ys: number[] = [];
    for (const a of layout.areas) xs.push(a.x, a.x + a.w), ys.push(a.y, a.y + a.h);
    for (const f of layout.features) xs.push(f.x, f.x + f.w), ys.push(f.y, f.y + f.h);
    for (const t of layout.tokens) xs.push(t.x, t.x + size(t)), ys.push(t.y, t.y + size(t));
    for (const e of layout.exits) xs.push(e.x, e.x + 1), ys.push(e.y, e.y + 1);
    const minX = Math.min(...xs);
    const minY = Math.min(...ys);
    const w = Math.max(...xs) - minX;
    const h = Math.max(...ys) - minY;
    // Exits that lead off the map are labelled outside the wall, so the sides they sit on need room.
    let padL = 30;
    let padR = 30;
    let padT = 32;
    const narrow = boxW < 520;
    for (const e of layout.exits) {
      if (layout.areas.some((a) => a.id === e.to)) continue;
      const edge = exitEdge(e, layout);
      if (edge === "W") padL = narrow ? 100 : 160;
      if (edge === "E") padR = narrow ? 84 : 120;
      if (edge === "N") padT = 52;
    }
    return { minX, minY, w, h, padL, padR, padT, padB: 44 };
  }, [layout, empty, boxW < 520]);

  const avail = Math.max(200, boxW - 16);
  let cell = 32;
  if (g) {
    const all = Math.floor((avail - g.padL - g.padR) / g.w);
    // A map too wide for the box is scaled to fit the hero's area and the foes in view (down to 14 px a square) before it scrolls.
    let fitW = heroArea?.w ?? 0;
    if (layout && hero && heroArea) {
      const near = layout.tokens.filter((t) => t.kind === "monster" && !t.down);
      const lo = Math.min(heroArea.x, ...near.map((t) => t.x));
      const hi = Math.max(heroArea.x + heroArea.w, ...near.map((t) => t.x + size(t)));
      fitW = Math.min(hi - lo, g.w);
    }
    const heroFit = fitW ? Math.floor((avail - g.padL - g.padR) / fitW) : 32;
    cell = all >= 20 ? Math.min(all, 40) : Math.max(14, Math.min(heroFit, 40));
  }

  // Scroll a big map to the hero's area when the hero changes area, and follow the hero when it leaves the visible part.
  const scrollRef = useRef<HTMLDivElement>(null);
  const lastArea = useRef<string | undefined>(undefined);
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !g || !hero || !boxW) return;
    const areaChanged = lastArea.current !== heroArea?.id;
    lastArea.current = heroArea?.id;
    const hx = g.padL + (hero.x - g.minX) * cell;
    const hy = g.padT + (hero.y - g.minY) * cell;
    const hs = cell * size(hero);
    const visible = hx >= el.scrollLeft && hx + hs <= el.scrollLeft + el.clientWidth && hy >= el.scrollTop && hy + hs <= el.scrollTop + el.clientHeight;
    if (areaChanged && heroArea) {
      el.scrollLeft = Math.max(0, g.padL + (heroArea.x - g.minX) * cell - 20);
      el.scrollTop = Math.max(0, g.padT + (heroArea.y - g.minY) * cell - 20);
      if (el.clientWidth && (hx < el.scrollLeft || hx + hs > el.scrollLeft + el.clientWidth)) el.scrollLeft = Math.max(0, hx - el.clientWidth / 2);
      if (el.clientHeight && (hy < el.scrollTop || hy + hs > el.scrollTop + el.clientHeight)) el.scrollTop = Math.max(0, hy - el.clientHeight / 2);
    } else if (!visible && el.clientWidth) {
      el.scrollLeft = Math.max(0, hx - el.clientWidth / 2);
      el.scrollTop = Math.max(0, hy - el.clientHeight / 2);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [heroArea?.id, hero?.x, hero?.y, cell, boxW, open, !!g]);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    writeOpen(next);
  };

  const changes = layout ? describeChanges(before, layout) : [];
  const title = layout?.name || heroArea?.name || "Map";
  const foesNear = layout && hero
    ? layout.tokens.filter((t) => t.kind === "monster" && !t.down && distanceFt(hero, t) <= 15).length
    : 0;

  if (empty) {
    return (
      <div className="map-panel" role="region" aria-label="Map">
        <div className="map-head">
          <span className="map-title">🗺 Map</span>
        </div>
        <div className="map-empty">
          <div className="map-empty-glyph" aria-hidden>🗺</div>
          <p>No map yet.</p>
          <div className="small">The Dungeon Master draws one once the scene has a clear shape: rooms, doors and who stands where.</div>
        </div>
      </div>
    );
  }
  if (!layout || !g) return null;

  const X = (v: number) => g.padL + (v - g.minX) * cell;
  const Y = (v: number) => g.padT + (v - g.minY) * cell;
  const width = g.padL + g.padR + g.w * cell;
  const height = g.padT + g.padB + g.h * cell;
  const fs = Math.max(10, cell * 0.3);

  const labels = uniqueLabels(layout.tokens, hero?.id);
  const combatantOf = (t: MapToken) => {
    const n = (t.combatant || t.name).toLowerCase();
    return combat?.active ? combat.combatants.find((c) => c.name.toLowerCase() === n) : undefined;
  };

  const chosenToken = pick?.kind === "token" ? layout.tokens.find((t) => t.id === pick.id) : undefined;
  const chosenExit = pick?.kind === "exit" ? layout.exits.find((e) => e.id === pick.id) : undefined;

  const readout = (() => {
    if (chosenToken) {
      const t = chosenToken;
      if (t.id === hero?.id) return <><b>{t.name}</b> — you, at {squareName(t.x, t.y)}</>;
      if (!hero) return <><b>{t.name}</b> at {squareName(t.x, t.y)}</>;
      const d = distanceFt(hero, t);
      const c = combatantOf(t);
      const range = t.kind === "monster" ? rangeHint(character, d) : "";
      return (
        <>
          <b>{t.name}</b> — {d} ft{range ? `, ${range}` : ""}
          {c && <> · AC {c.ac} · {c.hp}/{c.max_hp} HP</>}
          {(t.down || (c && c.hp <= 0)) && <> · down</>}
        </>
      );
    }
    if (chosenExit) {
      const e = chosenExit;
      return (
        <>
          <b>{e.name}</b> ({e.kind}, {e.state}) — leads to {exitDestination(e, layout)}
          {hero && <> · {exitDistanceFt(hero, e)} ft from you</>}
        </>
      );
    }
    return <span className="muted">Click a token or an exit to measure from you{hero ? ` (${squareName(hero.x, hero.y)})` : ""}.</span>;
  })();

  const select = (p: NonNullable<Pick>) => setPick((cur) => (cur && cur.kind === p.kind && cur.id === p.id ? null : p));
  const onKey = (p: NonNullable<Pick>) => (ev: React.KeyboardEvent) => {
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      select(p);
    }
  };

  const ghosts = before && !placeChanged(before, layout)
    ? layout.tokens.flatMap((t) => {
        const old = before.tokens.find((o) => o.id === t.id);
        return old && (old.x !== t.x || old.y !== t.y) ? [{ t, old }] : [];
      })
    : [];

  const tokenCentre = (t: MapToken, x = t.x, y = t.y) => ({ cx: X(x) + (cell * size(t)) / 2, cy: Y(y) + (cell * size(t)) / 2 });

  const summary = `${title}${hero ? ` · you at ${squareName(hero.x, hero.y)}` : ""}${foesNear ? ` · ${foesNear} foe${foesNear === 1 ? "" : "s"} within 15 ft` : ""}`;

  return (
    <div className="map-panel" role="region" aria-label="Map">
      <div className="map-head">
        <span className="map-title" title={summary}>🗺 {open ? title : summary}</span>
        {changes.length > 0 && <span className="map-chip" title={changes.join(" · ")}>{changes.slice(0, 2).join(" · ")}{changes.length > 2 ? ` +${changes.length - 2}` : ""}</span>}
        {open && (
          <button className="link" onClick={() => setTall((t) => !t)} aria-pressed={tall} title="Give the map more height">
            {tall ? "Shrink" : "Expand"}
          </button>
        )}
        <button className="link" onClick={toggle} aria-expanded={open}>{open ? "Hide" : "Show map"}</button>
      </div>
      {open && (
        <>
          <div className="map-body" ref={boxRef}>
            <div className={`map-scroll${tall ? " tall" : ""}`} ref={scrollRef}>
              <svg
                width={width}
                height={height}
                viewBox={`0 0 ${width} ${height}`}
                role="group"
                aria-label={`Map of ${title}: ${layout.tokens.length} creatures, ${layout.exits.length} exits`}
                style={{ display: "block", margin: "0 auto" }}
              >
                {Array.from({ length: g.w }, (_, i) => (
                  <text key={`c${i}`} x={X(g.minX + i) + cell / 2} y={g.padT - 8} fontSize={Math.max(9, cell * 0.3)} fill={DIM} textAnchor="middle">{colName(g.minX + i)}</text>
                ))}
                {Array.from({ length: g.h }, (_, j) => (
                  <text key={`r${j}`} x={g.padL - 8} y={Y(g.minY + j) + cell / 2 + 4} fontSize={Math.max(9, cell * 0.3)} fill={DIM} textAnchor="end">{g.minY + j + 1}</text>
                ))}

                {layout.areas.map((a) => (
                  <g key={a.id}>
                    <rect x={X(a.x)} y={Y(a.y)} width={a.w * cell} height={a.h * cell} fill="#2e2720" stroke="#7a6a52" strokeWidth={3} />
                    {Array.from({ length: a.w - 1 }, (_, i) => (
                      <line key={`v${i}`} x1={X(a.x + i + 1)} y1={Y(a.y)} x2={X(a.x + i + 1)} y2={Y(a.y + a.h)} stroke="#4a3f33" strokeWidth={1} />
                    ))}
                    {Array.from({ length: a.h - 1 }, (_, i) => (
                      <line key={`h${i}`} x1={X(a.x)} y1={Y(a.y + i + 1)} x2={X(a.x + a.w)} y2={Y(a.y + i + 1)} stroke="#4a3f33" strokeWidth={1} />
                    ))}
                    <text x={X(a.x) + 5} y={Y(a.y) + fs + 1} fontSize={fs} fill={DIM} fontStyle="italic" style={{ paintOrder: "stroke", stroke: "#2e2720", strokeWidth: 3 }}>{a.name}</text>
                  </g>
                ))}

                {layout.features.map((f, i) => {
                  const blocks = f.blocks !== false;
                  return (
                    <g key={`${f.name}${i}`}>
                      <title>{f.name}{blocks ? " (blocks movement)" : ""}</title>
                      <rect x={X(f.x) + 2} y={Y(f.y) + 2} width={f.w * cell - 4} height={f.h * cell - 4} rx={3} fill={blocks ? "#5a4a36" : "#3e3428"} stroke={blocks ? "#9a8566" : "#6a5a44"} strokeWidth={1.5} strokeDasharray={blocks ? undefined : "4 3"} />
                      {f.w * f.h > 1 && <text x={X(f.x) + (f.w * cell) / 2} y={Y(f.y) + (f.h * cell) / 2 + 4} fontSize={fs} fill="#ece2cf" textAnchor="middle" pointerEvents="none">{f.w * cell > f.name.length * fs * 0.55 ? f.name : f.name.slice(0, Math.max(2, Math.floor((f.w * cell) / (fs * 0.6))))}</text>}
                    </g>
                  );
                })}

                {layout.exits.map((e) => {
                  const edge = exitEdge(e, layout);
                  const x0 = X(e.x);
                  const y0 = Y(e.y);
                  const [x1, y1, x2, y2] =
                    edge === "N" ? [x0, y0, x0 + cell, y0]
                    : edge === "S" ? [x0, y0 + cell, x0 + cell, y0 + cell]
                    : edge === "W" ? [x0, y0, x0, y0 + cell]
                    : [x0 + cell, y0, x0 + cell, y0 + cell];
                  const horiz = edge === "N" || edge === "S";
                  const col = e.state === "locked" ? RED : "#c9b48a";
                  const sel = pick?.kind === "exit" && pick.id === e.id;
                  const mx = (x1 + x2) / 2;
                  const my = (y1 + y2) / 2;
                  const onMap = layout.areas.some((a) => a.id === e.to);
                  const dest = exitDestination(e, layout);
                  const arrow = edge === "N" ? "↑" : edge === "S" ? "↓" : edge === "W" ? "←" : "→";
                  const out = edge === "N" ? -1 : edge === "S" ? 1 : edge === "W" ? -1 : 1;
                  // Off-map exits are labelled outside the wall; exits between rooms get a small label just inside.
                  let lx = mx;
                  let ly = my;
                  let anchor: "start" | "middle" | "end" = "middle";
                  if (!onMap) {
                    if (horiz) ly = my + out * (out > 0 ? 16 : 22);
                    else {
                      lx = mx + out * (out > 0 ? 6 : 34);
                      ly = my + 4;
                      anchor = out > 0 ? "start" : "end";
                    }
                  } else if (horiz) {
                    ly = out > 0 ? my - 6 : my + 14;
                  } else {
                    lx = mx - out * 5;
                    ly = my + 4;
                    anchor = out > 0 ? "end" : "start";
                  }
                  const label = `${arrow} ${dest}`;
                  return (
                    <g key={e.id} className="map-hit" role="button" tabIndex={0} aria-label={`${e.name}, ${e.kind}, ${e.state}, leads to ${dest}`} aria-pressed={sel} onClick={() => select({ kind: "exit", id: e.id })} onKeyDown={onKey({ kind: "exit", id: e.id })}>
                      <title>{`${e.name} (${e.kind}, ${e.state}) leads to ${dest}`}</title>
                      <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="#2e2720" strokeWidth={8} />
                      {e.kind === "stairs" &&
                        Array.from({ length: 5 }, (_, i) => {
                          const t = (i + 0.5) / 5;
                          const px = x1 + (x2 - x1) * t;
                          const py = y1 + (y2 - y1) * t;
                          return horiz ? <line key={i} x1={px} y1={py - 5} x2={px} y2={py + 5} stroke={col} strokeWidth={2} /> : <line key={i} x1={px - 5} y1={py} x2={px + 5} y2={py} stroke={col} strokeWidth={2} />;
                        })}
                      {e.kind === "window" && (
                        <>
                          <line x1={x1 + (horiz ? 0 : -2)} y1={y1 + (horiz ? -2 : 0)} x2={x2 + (horiz ? 0 : -2)} y2={y2 + (horiz ? -2 : 0)} stroke="#9fc5d9" strokeWidth={1.5} />
                          <line x1={x1 + (horiz ? 0 : 2)} y1={y1 + (horiz ? 2 : 0)} x2={x2 + (horiz ? 0 : 2)} y2={y2 + (horiz ? 2 : 0)} stroke="#9fc5d9" strokeWidth={1.5} />
                        </>
                      )}
                      {e.kind !== "stairs" && e.kind !== "window" && (e.state === "open" ? (
                        // an open way: a gap with two jambs, and a swung leaf for a door or gate
                        <>
                          {(e.kind === "door" || e.kind === "gate" || e.kind === "hatch") && (
                            horiz
                              ? <line x1={x1 + 2} y1={y1} x2={x1 + 2} y2={y1 - out * cell * 0.5} stroke={col} strokeWidth={4} strokeLinecap="round" />
                              : <line x1={x1} y1={y1 + 2} x2={x1 - out * cell * 0.5} y2={y1 + 2} stroke={col} strokeWidth={4} strokeLinecap="round" />
                          )}
                          <circle cx={x1} cy={y1} r={2.5} fill={col} />
                          <circle cx={x2} cy={y2} r={2.5} fill={col} />
                        </>
                      ) : (
                        <line x1={x1} y1={y1} x2={x2} y2={y2} stroke={col} strokeWidth={5} strokeLinecap="round" />
                      ))}
                      {e.state === "locked" && (
                        <g>
                          <rect x={mx - 5} y={my - 3} width={10} height={8} rx={1.5} fill={RED} stroke={INK} strokeWidth={1} />
                          <path d={`M ${mx - 3} ${my - 3} v -2.5 a 3 3 0 0 1 6 0 v 2.5`} fill="none" stroke={RED} strokeWidth={1.8} />
                        </g>
                      )}
                      <rect x={Math.min(x1, x2) - 6} y={Math.min(y1, y2) - 6} width={Math.abs(x2 - x1) + 12} height={Math.abs(y2 - y1) + 12} fill="transparent" />
                      {sel && <rect x={Math.min(x1, x2) - 8} y={Math.min(y1, y2) - 8} width={Math.abs(x2 - x1) + 16} height={Math.abs(y2 - y1) + 16} rx={5} fill="none" stroke={GOLD_HI} strokeWidth={2} strokeDasharray="3 2" />}
                      <text x={lx} y={ly} fontSize={Math.max(9, cell * 0.27)} fill={GOLD_HI} textAnchor={anchor} pointerEvents="none" style={{ paintOrder: "stroke", stroke: onMap ? "#2e2720" : INK, strokeWidth: 3 }}>
                        {label.length > 24 && !onMap ? `${label.slice(0, 23)}…` : label.length > 14 ? `${label.slice(0, 13)}…` : label}
                        {e.state !== "open" ? ` (${e.state})` : ""}
                      </text>
                    </g>
                  );
                })}

                {ghosts.map(({ t, old }) => {
                  const a = tokenCentre(t, old.x, old.y);
                  const b = tokenCentre(t);
                  const r = cell * size(t) * 0.38;
                  return (
                    <g key={`ghost-${t.id}`} pointerEvents="none">
                      <line x1={a.cx} y1={a.cy} x2={b.cx} y2={b.cy} stroke={t.kind === "hero" ? GOLD : RED} strokeWidth={2} strokeDasharray="2 4" opacity={0.9} />
                      <circle cx={a.cx} cy={a.cy} r={r} fill="none" stroke={t.kind === "hero" ? GOLD : t.kind === "monster" ? RED : BLUE} strokeWidth={2} strokeDasharray="4 3" opacity={0.85} />
                    </g>
                  );
                })}

                {hero && chosenToken && chosenToken.id !== hero.id && (() => {
                  const a = tokenCentre(hero);
                  const b = tokenCentre(chosenToken);
                  return <line x1={a.cx} y1={a.cy} x2={b.cx} y2={b.cy} stroke={GOLD_HI} strokeWidth={2} strokeDasharray="6 4" pointerEvents="none" />;
                })()}
                {hero && chosenExit && (() => {
                  const a = tokenCentre(hero);
                  return <line x1={a.cx} y1={a.cy} x2={X(chosenExit.x) + cell / 2} y2={Y(chosenExit.y) + cell / 2} stroke={GOLD_HI} strokeWidth={2} strokeDasharray="6 4" pointerEvents="none" />;
                })()}

                {[...layout.tokens].sort((a, b) => Number(a.kind === "hero") - Number(b.kind === "hero")).map((t) => {
                  const { cx, cy } = tokenCentre(t);
                  const r = cell * size(t) * 0.4;
                  const isHero = t.id === hero?.id;
                  const c = combatantOf(t);
                  const down = !!t.down || (t.kind === "monster" && !!c && c.hp <= 0);
                  const fill = isHero ? GOLD : t.kind === "monster" ? RED : t.kind === "object" ? "#8a7f70" : BLUE;
                  const sel = pick?.kind === "token" && pick.id === t.id;
                  const letters = labels.get(t.id) ?? tokenLabel(t);
                  const tfs = Math.max(10, cell * 0.3 * (size(t) > 1 ? 1.2 : 1));
                  return (
                    <g key={t.id} className="map-hit" role="button" tabIndex={0} opacity={down ? 0.5 : 1} aria-pressed={sel} aria-label={`${t.name}, ${isHero ? "you" : t.kind}${down ? ", down" : ""}, at ${squareName(t.x, t.y)}`} onClick={() => select({ kind: "token", id: t.id })} onKeyDown={onKey({ kind: "token", id: t.id })}>
                      <title>{t.name}</title>
                      {t.kind === "npc" ? (
                        <polygon points={`${cx},${cy - r * 1.15} ${cx + r * 1.15},${cy} ${cx},${cy + r * 1.15} ${cx - r * 1.15},${cy}`} fill={fill} stroke={INK} strokeWidth={2} />
                      ) : t.kind === "object" ? (
                        <rect x={cx - r * 0.7} y={cy - r * 0.7} width={r * 1.4} height={r * 1.4} rx={2} fill={fill} stroke={INK} strokeWidth={2} />
                      ) : (
                        <circle cx={cx} cy={cy} r={r} fill={fill} stroke={isHero ? "#fff3da" : INK} strokeWidth={isHero ? 3 : 2} />
                      )}
                      <text x={cx} y={cy + tfs * 0.35} fontSize={tfs} fontWeight={700} fill={INK} textAnchor="middle" pointerEvents="none">{letters}</text>
                      {down && (
                        <g pointerEvents="none" stroke="#fff" strokeWidth={2.5} strokeLinecap="round">
                          <line x1={cx - r * 0.7} y1={cy - r * 0.7} x2={cx + r * 0.7} y2={cy + r * 0.7} />
                          <line x1={cx + r * 0.7} y1={cy - r * 0.7} x2={cx - r * 0.7} y2={cy + r * 0.7} />
                        </g>
                      )}
                      {sel && <circle cx={cx} cy={cy} r={r + 7} fill="none" stroke={GOLD_HI} strokeWidth={2.5} pointerEvents="none" />}
                    </g>
                  );
                })}

                <g pointerEvents="none">
                  <line x1={g.padL} y1={height - 18} x2={g.padL + cell} y2={height - 18} stroke={DIM} strokeWidth={2} />
                  <line x1={g.padL} y1={height - 22} x2={g.padL} y2={height - 14} stroke={DIM} strokeWidth={2} />
                  <line x1={g.padL + cell} y1={height - 22} x2={g.padL + cell} y2={height - 14} stroke={DIM} strokeWidth={2} />
                  <text x={g.padL + cell + 8} y={height - 14} fontSize={11} fill={DIM}>1 square = 5 ft</text>
                </g>
              </svg>
            </div>
          </div>
          <div className="map-readout" aria-live="polite">{readout}</div>
          <div className="map-legend">
            <span><svg width="16" height="16" aria-hidden><circle cx="8" cy="8" r="6" fill={GOLD} stroke="#fff3da" strokeWidth="2" /></svg> You</span>
            <span><svg width="16" height="16" aria-hidden><circle cx="8" cy="8" r="6" fill={RED} /></svg> Foe</span>
            <span><svg width="16" height="16" aria-hidden><polygon points="8,1 15,8 8,15 1,8" fill={BLUE} /></svg> Neutral</span>
            <span><svg width="16" height="16" aria-hidden><rect x="1" y="4" width="14" height="8" rx="2" fill="#5a4a36" stroke="#9a8566" /></svg> Blocks movement</span>
            <span><svg width="16" height="16" aria-hidden><line x1="1" y1="8" x2="15" y2="8" stroke="#c9b48a" strokeWidth="4" /></svg> Door</span>
            <span><svg width="16" height="16" aria-hidden><rect x="3" y="3" width="10" height="10" rx="2" fill="#8a7f70" stroke={INK} strokeWidth="1.5" /></svg> Object</span>
            <span><svg width="16" height="16" aria-hidden><line x1="1" y1="8" x2="15" y2="8" stroke="#2e2720" strokeWidth="8" />{[3, 6, 9, 12].map((x) => <line key={x} x1={x} y1="3" x2={x} y2="13" stroke="#c9b48a" strokeWidth="2" />)}</svg> Stairs</span>
            <span><svg width="16" height="16" aria-hidden><line x1="1" y1="8" x2="15" y2="8" stroke="#2e2720" strokeWidth="8" /><line x1="1" y1="6.5" x2="15" y2="6.5" stroke="#9fc5d9" strokeWidth="1.5" /><line x1="1" y1="9.5" x2="15" y2="9.5" stroke="#9fc5d9" strokeWidth="1.5" /></svg> Window</span>
            <span><svg width="16" height="16" aria-hidden><line x1="1" y1="8" x2="15" y2="8" stroke={RED} strokeWidth="4" /></svg> Locked exit</span>
            <span><svg width="16" height="16" aria-hidden><circle cx="8" cy="8" r="5" fill="none" stroke={GOLD} strokeWidth="2" strokeDasharray="3 2" /></svg> Where you were</span>
            <span><svg width="16" height="16" aria-hidden><circle cx="8" cy="8" r="5" fill="none" stroke={RED} strokeWidth="2" strokeDasharray="3 2" /></svg> Where a foe was</span>
            <span>✕ down</span>
          </div>
          <details className="map-list">
            <summary>Who is where</summary>
            <ul>
              {layout.tokens.map((t) => (
                <li key={t.id}>
                  {t.name} at {squareName(t.x, t.y)}
                  {hero && t.id !== hero.id ? `, ${distanceFt(hero, t)} ft` : t.id === hero?.id ? " (you)" : ""}
                  {t.down ? ", down" : ""}
                </li>
              ))}
              {layout.exits.map((e) => (
                <li key={e.id}>{e.name} ({e.kind}, {e.state}) at {squareName(e.x, e.y)}, leads to {exitDestination(e, layout)}</li>
              ))}
            </ul>
          </details>
        </>
      )}
    </div>
  );
}
