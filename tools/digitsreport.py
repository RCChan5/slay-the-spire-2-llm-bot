"""How the digit matcher did beside the big reader (stsbot/shadow.py), from the logs.

    python -m tools.digitsreport [logs/20261223*.jsonl]
"""

import json
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    files = [Path(a) for a in sys.argv[1:]] or sorted((ROOT / "logs").glob("*.jsonl"))
    count = {way: {k: Counter() for k in ("same", "unsure", "missing", "differ", "extra")} for way in ("plain", "checked")}
    looks, seconds, errors, other = 0, [], Counter(), Counter()
    for f in files:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            if '"digits"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("kind") != "digits":
                continue
            looks += 1
            if "error" in r:
                errors[r["error"]] += 1
                continue
            seconds.append(r["seconds"])
            for way in count:
                for what in ("same", "unsure", "missing"):
                    count[way][what].update((r.get(way) or {}).get(what) or {})
                for what in ("differ", "extra"):
                    found = (r.get(way) or {}).get(what) or []
                    count[way][what].update(d[0] for d in found)
                    if way == "checked":
                        other.update((what, *d[:3 if what == "differ" else 2]) for d in found)
    if not looks:
        raise SystemExit("no looks in the logs: start the bot with STSBOT_ON=digits")
    print(f"{looks} looks" + (f", {statistics.median(seconds):.2f} s each" if seconds else "") + f", {sum(errors.values())} errors")
    for way, what in (("plain", "the matcher alone"), ("checked", "after the two checks")):
        print(f"\n{what:22}{'same':>7}{'unsure':>8}{'missing':>9}{'differ':>8}{'extra':>7}")
        for kind in ("energy", "hp", "block", "cost", "stack", "intent"):
            print(f"  {kind:20}" + "".join(f"{count[way][k][kind]:>{w}}" for k, w in (
                ("same", 7), ("unsure", 8), ("missing", 9), ("differ", 8), ("extra", 7))))
    if other:
        print("\nafter the two checks (differ: matcher, then reader; the pictures shots/digits_* tell who is right):")
        for (what, *d), n in other.most_common(40):
            print(f"  {n} x {what}: {' '.join(d)}")
    for e, n in errors.most_common(5):
        print(f"{n} x {e}")


if __name__ == "__main__":
    main()
