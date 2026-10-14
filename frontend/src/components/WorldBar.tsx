import { useState } from "react";
import type { CombatState } from "../types";

interface Scene {
  location: string;
  description: string;
  present: string[];
  exits: string;
}

/** Mirrors backend/app/scene.py's plain-text layout. */
export function parseAtlas(text: string): { scene: Scene; locations: [string, string][] } {
  const scene: Scene = { location: "", description: "", present: [], exits: "" };
  const locations: [string, string][] = [];
  let inLocations = false;
  for (const raw of (text || "").split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("#")) {
      inLocations = line.toLowerCase().includes("location");
      continue;
    }
    if (!inLocations) {
      const colon = line.indexOf(":");
      if (colon < 0) continue;
      const label = line.slice(0, colon).trim().toLowerCase();
      const rest = line.slice(colon + 1).trim();
      if (label === "scene") scene.location = rest;
      else if (label === "description") scene.description = rest;
      else if (label === "present") scene.present = rest.split(";").map((p) => p.trim()).filter(Boolean);
      else if (label === "exits") scene.exits = rest;
    } else if (line.startsWith("-") || line.startsWith("*")) {
      const body = line.slice(1).trim();
      const colon = body.indexOf(":");
      locations.push(colon >= 0 ? [body.slice(0, colon).trim(), body.slice(colon + 1).trim()] : [body, ""]);
    } else if (locations.length) {
      locations[locations.length - 1][1] += ` ${line}`;
    }
  }
  return { scene, locations };
}

export function SceneCard({ atlas }: { atlas: string }) {
  const [open, setOpen] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const { scene, locations } = parseAtlas(atlas);
  if (!scene.location && !locations.length) return null;
  return (
    <div className={`scene-card ${open ? "open" : ""}`}>
      <button className="scene-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="scene-pin" aria-hidden>📍</span>
        <span className="scene-name">{scene.location || "Unknown place"}</span>
        <span className="scene-toggle">{open ? "Hide" : "Surroundings"}</span>
      </button>
      {open && (
        <div className="scene-body">
          {scene.description && <p className="scene-desc">{scene.description}</p>}
          {scene.present.length > 0 && (
            <p><span className="scene-label">Here</span>{scene.present.join(" · ")}</p>
          )}
          {scene.exits && <p><span className="scene-label">Exits</span>{scene.exits}</p>}
          {locations.length > 0 && (
            <>
              <button className="link" onClick={() => setShowAll(!showAll)}>
                {showAll ? "Hide known places" : `Known places (${locations.length})`}
              </button>
              {showAll && (
                <ul className="scene-places">
                  {locations.map(([name, text]) => (
                    <li key={name}><strong>{name}</strong>{text && ` · ${text}`}</li>
                  ))}
                </ul>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function CombatTracker({ combat, hero, heroHp, heroMaxHp }: {
  combat: CombatState | null;
  hero: string;
  heroHp: number;
  heroMaxHp: number;
}) {
  if (!combat?.active) return null;
  const rows = [
    ...combat.combatants.map((c) => ({ ...c, isHero: false })),
    ...(combat.hero_init != null
      ? [{ name: hero, init: combat.hero_init, hp: heroHp, max_hp: heroMaxHp, ac: 0, base: "", monster: null, isHero: true }]
      : []),
  ].sort((a, b) => b.init - a.init || Number(b.isHero) - Number(a.isHero));
  return (
    <div className="combat-tracker" role="region" aria-label="Combat tracker">
      <div className="combat-title">⚔️ Combat · initiative order</div>
      <ol className="combat-rows">
        {rows.map((r) => {
          const pct = Math.max(0, Math.min(100, (r.hp / Math.max(1, r.max_hp)) * 100));
          const down = r.hp <= 0;
          return (
            <li key={r.name} className={`${r.isHero ? "hero" : ""} ${down ? "down" : ""}`}>
              <span className="init">{r.init}</span>
              <span className="who">{r.name}</span>
              <span className="hpbar" title={`${r.hp}/${r.max_hp} HP`}>
                <span style={{ width: `${pct}%` }} className={pct <= 25 ? "low" : ""} />
              </span>
              <span className="hp">{down ? "down" : `${r.hp}/${r.max_hp}`}</span>
              {!r.isHero && <span className="ac">AC {r.ac}</span>}
            </li>
          );
        })}
      </ol>
      {combat.hero_init == null && <div className="muted small">{hero} hasn't rolled initiative yet.</div>}
    </div>
  );
}
