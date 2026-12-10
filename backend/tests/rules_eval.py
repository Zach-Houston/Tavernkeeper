"""Evaluator for the model-in-the-loop rules scenarios.

From backend/:  python -m tests.rules_eval --runs 3 [--model gemma4:31b] [--set original|heldout|all] [--only <substring>] [--out file.json]

The scenarios come in two sets: the original ones (rules_scenarios.py) and the held-out ones (rules_scenarios_heldout.py,
names starting `heldout.`), written without looking at how the app passes the originals. Compare the two accuracies to see
whether the app's score on the originals is real. --set picks one (default all); --only still filters by name on top of it.

Runs every scenario N times against the live Ollama through the real engine and prints a per-scenario table, the
accuracy of each run and the average. It uses a fresh temp database per scenario (AIDND_DATA_DIR points at a temp
folder too) and never touches the user's campaigns; only the JSON report goes to the repo's gitignored data/rules-eval/.
"""

from __future__ import annotations

import os
import sys
import tempfile

if __name__ == "__main__":  # before the app is imported, so db.DATA_DIR can't be the user's data folder
    os.environ["AIDND_DATA_DIR"] = tempfile.mkdtemp(prefix="aidnd-rules-eval-")

import argparse
import asyncio
import json
import time
import types
from pathlib import Path

import random

from app import builder, db, dice, embed, engine, maps, ollama, rolls
from app.character import Character
from app.content import load_template

from . import rules_scenarios_heldout  # noqa: F401  (registers the held-out scenarios into SCENARIOS)
from .rules_scenarios import SCENARIOS, SETTING, Dice, Outcome, Scenario, Story

REPORT_DIR = Path(__file__).resolve().parents[2] / "data" / "rules-eval"
SCENARIO_TIMEOUT = 900


SETS = ("original", "heldout", "all")


def scenario_set(sc: Scenario) -> str:
    """"heldout" for scenarios named heldout.*, "original" for the rest."""
    return "heldout" if sc.name.startswith("heldout.") else "original"


def select(scenarios: list[Scenario], which: str = "all", only: str | None = None) -> list[Scenario]:
    return [s for s in scenarios if (which == "all" or scenario_set(s) == which) and (not only or only in s.name)]


class HarnessError(RuntimeError):
    """Something other than the model went wrong (Ollama unreachable, a bug here): not scored as a failure."""


def _hero(cid: int) -> Character:
    return Character.model_validate(db.get_campaign(cid)["character"])


def _first_pending(cid: int) -> tuple[dict, int] | None:
    dms = [m for m in db.list_messages(cid) if m["role"] == "dm"]
    if not dms:
        return None
    msg = dms[-1]
    for i, r in enumerate(msg["data"].get("requests", [])):
        if not r.get("resolved"):
            return msg, i
    return None


def _layout(cid: int) -> dict:
    """The scene's map as the API returns it (areas, exits, tokens, the hero's distances); no areas when there is none."""
    camp = db.get_campaign(cid)
    return maps.to_json(camp.get("layout"), camp["character"].get("name", ""))


async def _drain(gen, o: Outcome) -> None:
    async for event in gen:
        if event["type"] == "error":
            o.errors.append(event["error"])


async def play(sc: Scenario, workdir: Path, model: str | None = None, seed: int = 0) -> Outcome:
    """Set the scenario up in a fresh database, play it, and return what a checker needs."""
    db.init(workdir / f"{sc.name}-{seed}.sqlite3")
    if model:
        db.update_settings({"model": model})
    hero = sc.hero()
    fields = load_template("blank")
    fields.update(name=sc.name, setting=SETTING, monsters=sc.monsters, character=hero.dump())
    cid = db.create_campaign(fields)["id"]
    story = Story(cid)
    sc.story(story)
    if sc.combat is not None:
        db.add_snapshot("encounters", cid, story.last_id, json.dumps(sc.combat))
    if sc.layout is not None:  # the same write as PUT /api/campaigns/{id}/map
        layout, errors = maps.set_layout(sc.layout)
        if layout is None:
            raise HarnessError(f"{sc.name}: the seeded layout is invalid: {errors}")
        db.add_snapshot("layouts", cid, story.last_id, maps.dumps(layout))
    hero_before, combat_before = _hero(cid), db.get_campaign(cid)["combat"]
    base_id = story.last_id

    # The app's own dice for monsters come from a seeded generator, so a run can be repeated.
    seeded = random.Random(f"{sc.name}:{seed}")
    real_random = dice.random
    dice.random = types.SimpleNamespace(SystemRandom=lambda: seeded, Random=random.Random)
    o = Outcome(scenario=sc, hero_before=hero_before, hero=hero_before, combat_before=combat_before,
                combat=combat_before, messages=[], layout_before=_layout(cid), layout=_layout(cid))
    try:
        if sc.action:
            await _drain(engine.player_turn(cid, sc.action), o)
        elif not sc.rolls:
            await _drain(engine.run_dm(cid), o)
        for faces in sc.rolls or []:
            pending = _first_pending(cid)
            if pending is None:
                o.notes.append("no roll request was left to resolve")
                break
            msg, index = pending
            o.resolved.append(engine.resolve_pending(db.get_campaign(cid), msg["id"], index, Dice(*faces, seed=seed)))
            o.hero_after_roll.append(_hero(cid))
            if not engine.awaiting_more_rolls(msg["id"]):  # like the app: the DM waits for the rest of a batch of attacks
                await _drain(engine.run_dm(cid), o)
    finally:
        dice.random = real_random
    camp = db.get_campaign(cid)
    o.hero, o.combat, o.layout = _hero(cid), camp["combat"], _layout(cid)
    o.messages = [m for m in db.list_messages(cid) if m["id"] > base_id]
    return o


def run_once(sc: Scenario, workdir: Path, model: str | None, seed: int) -> dict:
    """Play and check one scenario. Returns {passed, reason, seconds, transcript} or {error}."""
    start = time.time()
    last: Exception | None = None
    for _ in range(2):  # an unreachable or crashed Ollama is retried once; it is not a model failure
        try:
            o = asyncio.run(asyncio.wait_for(play(sc, workdir, model, seed), SCENARIO_TIMEOUT))
            break
        except (ollama.OllamaError, asyncio.TimeoutError, engine.TurnError) as e:
            last = e
    else:
        return {"error": f"{type(last).__name__}: {last}", "seconds": round(time.time() - start, 1)}
    if o.errors:
        passed, reason = False, "the model returned no usable reply: " + "; ".join(o.errors)
    else:
        try:
            passed, reason = sc.check(o)
        except Exception as e:  # noqa: BLE001  a checker bug fails this run (scored); it must not end the whole eval
            passed, reason = False, f"checker error: {type(e).__name__}"
    return {"passed": passed, "reason": reason, "seconds": round(time.time() - start, 1),
            "transcript": [{"role": m["role"], "text": m["content"][:1200]} for m in o.messages]}


def _preflight(model: str | None) -> str:
    settings = db.get_settings()
    want = model or settings["model"]
    try:
        names = asyncio.run(ollama.list_models(settings["ollama_url"]))
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"Can't reach Ollama at {settings['ollama_url']}: {e}")
    if want not in names:
        raise SystemExit(f"Model {want} is not installed (have: {', '.join(names)})")
    return want


def build_report(model: str, runs: int, which: str, scenarios: list[Scenario], results: dict[str, list[dict]]) -> dict:
    """The JSON report: per-run and average accuracy (harness errors excluded), accuracy by set, every result."""
    def accuracy(chosen: list[Scenario]) -> list[float]:
        per = []
        for run in range(runs):
            scored = [results[s.name][run] for s in chosen if run < len(results[s.name]) and "error" not in results[s.name][run]]
            per.append(sum(bool(r["passed"]) for r in scored) / len(scored) if scored else 0.0)
        return per

    def is_unscored(r: dict) -> bool:
        return bool(r.get("passed")) and "error" not in r and str(r.get("reason") or r.get("note") or "").lower().startswith("unscored")

    def unscored(chosen: list[Scenario]) -> int:
        return sum(is_unscored(r) for s in chosen for r in results[s.name][:runs])

    def scored_accuracy(chosen: list[Scenario]) -> float:
        """Accuracy where a pass noted "unscored" (no roll was ever requested) counts as a failure."""
        rs = [r for s in chosen for r in results[s.name][:runs] if "error" not in r]
        return sum(bool(r["passed"]) and not is_unscored(r) for r in rs) / len(rs) if rs else 0.0

    per_run = accuracy(scenarios)
    by_set = {}
    for name in ("original", "heldout"):
        chosen = [s for s in scenarios if scenario_set(s) == name]
        if chosen:
            per = accuracy(chosen)
            by_set[name] = {"scenarios": len(chosen), "per_run_accuracy": per, "average": sum(per) / len(per) if per else 0.0,
                            "unscored": unscored(chosen), "scored_accuracy": scored_accuracy(chosen)}
    return {"model": model, "runs": runs, "per_run_accuracy": per_run, "average": sum(per_run) / len(per_run) if per_run else 0.0,
            "unscored": unscored(scenarios), "scored_accuracy": scored_accuracy(scenarios),
            "set": which, "accuracy_by_set": by_set,
            "scenarios": {sc.name: {"set": scenario_set(sc), "category": sc.category} for sc in scenarios},
            "results": results}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--model", default=None)
    ap.add_argument("--set", dest="which", choices=SETS, default="all",
                    help="original: the first scenarios; heldout: the held-out ones; all (default): both")
    ap.add_argument("--only", default=None, help="run scenarios whose name contains this text")
    ap.add_argument("--out", default=None, help="JSON report path (default: data/rules-eval/<timestamp>.json)")
    args = ap.parse_args(argv)

    async def no_embeddings(settings):  # recall by embeddings is off, like in the tests
        return False
    embed.available = no_embeddings

    scenarios = select(SCENARIOS, args.which, args.only)
    if not scenarios:
        raise SystemExit("No scenario matches --set/--only")
    db.init(Path(tempfile.mkdtemp(prefix="aidnd-rules-eval-")) / "preflight.sqlite3")
    model = _preflight(args.model)
    workdir = Path(tempfile.mkdtemp(prefix="aidnd-rules-eval-"))
    print(f"Model {model}; set {args.which}; {len(scenarios)} scenarios x {args.runs} runs; data dir {db.DATA_DIR}", flush=True)

    results: dict[str, list[dict]] = {s.name: [] for s in scenarios}
    for run in range(args.runs):
        for sc in scenarios:
            r = run_once(sc, workdir, args.model, run)
            results[sc.name].append(r)
            tag = "ERROR" if "error" in r else "pass" if r["passed"] else "FAIL"
            print(f"run {run + 1} {sc.name:46s} {tag:5s} {r['seconds']:6.1f}s  {r.get('reason') or r.get('error') or ''}", flush=True)

    report = build_report(model, args.runs, args.which, scenarios, results)
    per_run, avg = report["per_run_accuracy"], report["average"]
    print("\nScenario".ljust(48) + "passes")
    for sc in scenarios:
        rs = results[sc.name]
        passes = sum(1 for r in rs if r.get("passed"))
        print(f"{sc.name:46s} {passes}/{len(rs)}  [{scenario_set(sc)}: {sc.category}]")
        for i, r in enumerate(rs):
            if not r.get("passed"):
                print(f"      run {i + 1}: {r.get('reason') or r.get('error')}")
    print("\nAccuracy per run: " + ", ".join(f"{a:.1%}" for a in per_run))
    print(f"Average over {args.runs} runs: {avg:.1%}")
    print(f"Scored accuracy (unscored passes count as failures): {report['scored_accuracy']:.1%}")
    for name, st in report["accuracy_by_set"].items():
        print(f"  {name}: unscored {st['unscored']}, scored accuracy {st['scored_accuracy']:.1%}")
    errors = sum(1 for rs in results.values() for r in rs if "error" in r)
    if errors:
        print(f"{errors} runs ended in harness/Ollama errors and are excluded from accuracy")

    out = Path(args.out) if args.out else REPORT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"Report: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
