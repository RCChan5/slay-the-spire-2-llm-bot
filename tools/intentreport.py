"""Could the bot have done without looking? What the switch "intents" would have skipped, from the logs of normal runs.

    python -m tools.intentreport logs/A.jsonl [logs/B.jsonl ...]

attack: a red number that is just what the enemy's order of moves says. Wrong: the tooltip told another number, or no attack.
quiet: no number, and by its order the enemy does not attack. Wrong: the second look found an attack.
A tooltip that could not be read says nothing and is counted apart.
"""

import json
import sys
from collections import Counter
from pathlib import Path


def verdict(r: dict) -> str:
    if r.get("used"):
        return "used"
    if r["what"] == "quiet":
        return "wrong" if r.get("found") else "right"
    attack, damage, hits = r["tooltip"]
    if attack is None or attack and not damage:
        return "unread"
    return "right" if attack and [damage, hits] == list(r["number"]) else "wrong"


def main(files) -> None:
    counts, seconds, wrong = Counter(), Counter(), []
    for f in files:
        for line in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            if '"intents"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") != "intents":
                continue
            v = verdict(r)
            counts[r["what"], v] += 1
            seconds[r["what"]] += r.get("seconds", 0)
            if v == "wrong":
                wrong.append(f"  {r.get('t', '')} turn {r['turn']}: {r['what']}, number {r.get('number')}, tooltip {r.get('tooltip')} "
                             f"{r.get('text', '')!r}, found {r.get('found')}")
    for what in ("attack", "quiet"):
        print(f"{what}: " + ", ".join(f"{counts[what, v]} {v}" for v in ("right", "wrong", "unread", "used"))
              + f"; {seconds[what]:.0f} s could be saved")
    print(*wrong, sep="\n")


if __name__ == "__main__":
    main(sys.argv[1:])
