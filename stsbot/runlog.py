"""One line per finished run in data/runs.jsonl, with the version of the bot that played it, so that a change can be
judged by the runs before and after it.

    python -m stsbot.runlog      # the runs, and the averages for each version

Change the bot between sets of runs, not during one: a run that two versions played counts for the one that ended it,
and is marked.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from . import ideas

ROOT = Path(__file__).resolve().parent.parent
RUNS_FILE = ROOT / "data" / "runs.jsonl"


def _version() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=5).stdout.strip() or "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


VERSION = _version()


def add(state, won: bool) -> dict:
    """state: run.Run at the end of the run."""
    fights = state.notes.finished()
    if state.notes.fight and not state.notes.fight["over"]:
        fights = fights + [state.notes._record(state.notes.fight)]
    kinds = defaultdict(list)
    for f in fights:
        kinds[f["kind"]].append(f["lost"])
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "version": VERSION, "off": sorted(ideas.off), "won": bool(won),
           "act": state.act, "floor": state.floor, "ascension": state.ascension, "build": state.build,
           "deck": len(state.deck.cards), "fights": {k: [len(v), sum(v)] for k, v in kinds.items()},
           "last_enemies": fights[-1]["names"] if fights else [], "mixed": getattr(state, "version", VERSION) != VERSION}
    try:
        RUNS_FILE.parent.mkdir(exist_ok=True)
        with RUNS_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass  # only a record; never let it stop the bot
    return rec


def load() -> list[dict]:
    try:
        return [json.loads(x) for x in RUNS_FILE.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def table(runs: list[dict]) -> str:
    out, groups = [], defaultdict(list)
    for r in runs:
        lost = "; ".join(f"{k} {hp / n:.0f} HP each ({n})" for k, (n, hp) in r["fights"].items() if n)
        name = r["version"] + (f" without {', '.join(r['off'])}" if r["off"] else "")
        out.append(f"{r['t'][:16]}  {name}{' (began on another version)' if r['mixed'] else ''}: "
                   f"{'WON' if r['won'] else 'died'} on floor {r['floor']}, {r['build']}; {lost}")
        groups[name].append(r)
    out.append("")
    for name, rs in groups.items():
        n = sum(k for r in rs for k, _ in r["fights"].values())
        hp = sum(h for r in rs for _, h in r["fights"].values())
        out.append(f"{name}: {len(rs)} run(s), {sum(r['won'] for r in rs)} won, floor {sum(r['floor'] for r in rs) / len(rs):.1f} "
                   f"on average, {hp / max(1, n):.1f} HP lost per fight")
    return "\n".join(out)


if __name__ == "__main__":
    print(table(load()) if load() else "no finished runs recorded yet")
