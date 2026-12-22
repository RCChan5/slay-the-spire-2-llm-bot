"""Does longer thinking lose less HP? Light against longer thinking on the scored questions of tools/ideasbench.py (PR 13).

    python -m tools.thinkeval [--minutes 7]

Each answer is scored by playing the made-up fight or act on: how much worse it is than the best answer there was. All
fights and card picks of ideasbench.json are asked, elites and bosses first. Light answers are taken from the last
ideasbench run (data/ideasbench.json) where it asked the same thing, so run that first; the missing ones are asked here.
Routes have no scored questions. Ask only while the bot is stopped: they share the model. It asks one question at a time,
prints a line for each, and stops by itself before the time is up; Ctrl+C or a kill also ends it with the summary.
Results: data/thinkeval.json.
"""

import argparse
import json
import signal
import statistics
import tempfile
import time
from pathlib import Path

from stsbot import llm
from tools import ideasbench as ib

ARMS = {"fights": "lookahead+rules", "picks": "rules"}  # ideasbench's arms closest to how the bot plays
DATA = ib.DATA


def stop(*_):
    raise KeyboardInterrupt


def light_answers() -> dict:
    """{(set, seed): result} from the last ideasbench run."""
    try:
        rows = json.loads((DATA / "ideasbench.json").read_text(encoding="utf-8"))
        return {(r["set"], r["seed"]): r for r in rows if ARMS.get(r["set"]) == r["arm"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def questions(data: dict) -> list:
    hard = {n for foes in ib.ELITE for n in foes} | set(ib.BOSSES)
    fights = sorted(data["fights"], key=lambda q: not hard & set(q["foes"]))  # elites and bosses first
    picks, out = list(data["picks"]), []
    while fights or picks:
        out += [("fights", q, bool(hard & set(q["foes"]))) for q in fights[:2]] + [("picks", q, True) for q in picks[:1]]
        fights, picks = fights[2:], picks[1:]
    return out


def summary(name: str, pairs: list) -> str:
    """pairs: (light, longer) results of the same questions."""
    pairs = [(a, b) for a, b in pairs if a["lost"] is not None and b["lost"] is not None]
    if not pairs:
        return f"{name}: no pairs"
    saved = [a["lost"] - b["lost"] for a, b in pairs]
    err = statistics.stdev(saved) / len(saved) ** 0.5 if len(saved) > 1 else 0.0
    light, longer = (sum(p[i]["lost"] for p in pairs) / len(pairs) for i in (0, 1))
    return (f"{name}: {len(pairs)} pairs; worse than the best answer by {light:.2f} light, {longer:.2f} longer; longer saves "
            f"{statistics.mean(saved):+.2f} (+/- {err:.2f}); better in {sum(s >= 0.5 for s in saved)}, worse in "
            f"{sum(s <= -0.5 for s in saved)}; seconds {statistics.mean(a['seconds'] for a, _ in pairs):.1f} light, "
            f"{statistics.mean(b['seconds'] for _, b in pairs):.1f} longer")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=7)
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, stop)
    if trouble := llm.problem():
        raise SystemExit(trouble)
    light, work = light_answers(), questions(json.loads(ib.FILE.read_text(encoding="utf-8")))
    print(f"{len(work)} questions, {sum((s, q['seed']) in light for s, q, _ in work)} light answers known already", flush=True)
    llm.DATA = Path(tempfile.mkdtemp())  # keep these questions out of the dashboard's list
    llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"
    end = time.time() + args.minutes * 60
    llm.warm_up()
    ask, took, gave_up, pairs = llm.ask, [], [], []

    def answer(s, q, careful):
        def forced(*a, **k):
            ans = ask(*a, **{**k, "careful": careful})
            took.append(llm.last["seconds"])
            gave_up.append(llm.last["gave_up"])
            return ans
        took.clear(), gave_up.clear()
        llm.ask = forced
        fn, arms = ib.SETS[s]
        on = dict(arms)[ARMS[s]]
        ib.ideas.off = {n for n in ib.ideas.NAMES if n not in on}
        got = fn(q, on)
        return {"lost": None if got is None else round(got[0], 1), "said": got and got[1], "seconds": round(sum(took), 1),
                "gave_up": any(gave_up)}

    try:
        for s, q, hard in work:
            if time.time() + llm.CAREFUL_TIMEOUT + 2 * llm.TIMEOUT > end:
                raise TimeoutError
            a = light.get((s, q["seed"])) or answer(s, q, False)
            b = answer(s, q, True)
            pairs.append((s, hard, q["seed"], a, b))
            print(f"{s:6s} {q['seed']} {'/'.join(q.get('foes', q.get('offers', [])))}: light {a['lost']} ({a['said']}, "
                  f"{a['seconds']}s) | longer {b['lost']} ({b['said']}, {b['seconds']}s)"
                  + (" ran out" if b["gave_up"] else ""), flush=True)
    except (KeyboardInterrupt, TimeoutError) as e:
        print("stopped early" if isinstance(e, KeyboardInterrupt) else "time is up", flush=True)
    print()
    print(summary("elite and boss fights", [p[3:] for p in pairs if p[0] == "fights" and p[1]]))
    print(summary("other fights", [p[3:] for p in pairs if p[0] == "fights" and not p[1]]))
    print(summary("card picks", [p[3:] for p in pairs if p[0] == "picks"]))
    print(f"ran out {sum(p[4]['gave_up'] for p in pairs)}, no answer {sum(p[4]['lost'] is None for p in pairs)} of {len(pairs)}")
    DATA.mkdir(exist_ok=True)
    (DATA / "thinkeval.json").write_text(json.dumps(pairs, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
