"""Ask Qwen4 real card offers from past runs again, as they were and with what taking each card did for
real players in place of the tiers, and count the picks that change.

    python -m tools.pickreplay [--minutes 9] [--n 60] [--builds]

Reads data/llm_history_all.jsonl (the questions as they were asked), writes data/pickreplay.json. The bot must be stopped:
both use the same model. The plain question is asked twice, because Qwen4 does not always give the same answer: only changes
beyond that say something about the numbers.

--builds: only offers made after the run had committed to a build, with that build's own card tiers
(context/ironclad_build_tiers.json) in place of the general ones; writes data/pickreplay_builds.json.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import tempfile
import time
from pathlib import Path

from stsbot import context as cx, ideas, llm
from stsbot.brain import PICK_RATE_HINT, PICK_SYSTEM, PICK_SYSTEM_RATES, build_tier_hint

DATA = llm.DATA
TIERS = "SABCDF"
LINE = re.compile(r"^- (.+?): (?:cost |\(not in)")


def offered(prompt: str) -> list[str]:
    return [m.group(1) for l in prompt.split("\nOffered cards:\n")[-1].split("\n") if (m := LINE.match(l))]


def with_rates(prompt: str) -> str:
    """The question as pick_prompt writes it with ideas.on("winrates")."""
    ideas.off.discard("winrates")
    head, tail = prompt.rsplit("\nOffered cards:\n", 1)
    out, last = [], 0
    for line in tail.split("\n"):
        m = LINE.match(line)
        out.append("- " + cx.card_line(m.group(1), rate=True) if m else line)
        last = len(out) if m else last
    ideas.off.add("winrates")
    out.insert(last, PICK_RATE_HINT)
    return head + "\nOffered cards:\n" + "\n".join(out)


def build_of(prompt: str) -> str | None:
    """The committed build of a question, if there is a card list for it."""
    m = re.search(r"Current build: ([^\n(]*?) \(committed", prompt)
    if not m:
        return None
    ideas.off.discard("buildtiers")
    build = cx.tier_list(m.group(1), 1)
    ideas.off.add("buildtiers")
    return build


def with_build_tiers(prompt: str) -> str:
    """The question as pick_prompt writes it with ideas.on("buildtiers")."""
    build = build_of(prompt)
    head, tail = prompt.rsplit("\nOffered cards:\n", 1)
    out, last = [], 0
    for line in tail.split("\n"):
        m = LINE.match(line)
        out.append("- " + cx.card_line(m.group(1), rate=True, build=build) if m else line)
        last = len(out) if m else last
    out.insert(last, build_tier_hint(build))
    return head + "\nOffered cards:\n" + "\n".join(out)


def questions(rows: list[dict], builds: bool = False) -> list[str]:
    """Each different card question once, newest first; only those with a number for an offered card (builds: with a tier
    in the committed build's list)."""
    seen, out = set(), []
    for r in reversed(rows):
        p = r.get("prompt")
        if not str(r.get("kind", "")).startswith("card pick") or not isinstance(p, str) or "\nOffered cards:\n" not in p:
            continue
        names = offered(p)
        key = tuple(names), re.sub(r"[^\n]*HP \d+[^\n]*", "", p.split("\nDeck: ")[-1].split("\n")[0])
        build = build_of(p) if builds else None
        if key in seen or not any(cx.build_tier(n, build) if builds else cx.pick_rate(n) for n in names):
            continue
        seen.add(key)
        out.append(p)
    return out


def facts(name: str) -> dict:
    r = cx.pick_rate(name) if name != "skip" else None
    return {"rate": r and round(r[0] - r[1], 1), "tier": cx.tier(name) if name != "skip" else None}


def summary(rows: list[dict]) -> str:
    done = [r for r in rows if all(r.get(k) for k in ("plain", "again", "rates"))]
    if not done:
        return "no question was answered in all three ways"
    noise = sum(r["plain"] != r["again"] for r in done)
    changed = [r for r in done if r["rates"] not in (r["plain"], r["again"])]
    lines = [f"{len(done)} offers. The same question twice: {noise} different picks. With real numbers: "
             f"{sum(r['plain'] != r['rates'] for r in done)} differ from the first answer, {len(changed)} from both."]
    for k in ("plain", "again", "rates"):
        got = [f["rate"] for r in done if (f := facts(r[k]))["rate"] is not None]
        lines.append(f"  {k:6s} skipped {sum(r[k] == 'skip' for r in done)}, the cards taken won "
                     f"{sum(got) / max(1, len(got)):+.1f} points against skipping them ({len(got)} cards); "
                     f"clearly bad ones (-3 or worse): {sum(g <= -3 for g in got)}")
    lower = 0
    for r in changed:
        a, b = facts(r["plain"]), facts(r["rates"])
        worse = bool(a["tier"] and b["tier"] and TIERS.index(b["tier"]) > TIERS.index(a["tier"]))
        lower += worse
        lines.append(f"  {r['build'] or '?'}: {r['plain']} ({a['tier']}, {a['rate']}) -> {r['rates']} ({b['tier']}, {b['rate']})"
                     + ("  AGAINST THE GUIDE'S TIERS" if worse else ""))
    lines.append(f"{lower} of the {len(changed)} changed picks have a lower tier in the guide than the card taken before.")
    return "\n".join(lines)


def builds_summary(rows: list[dict]) -> str:
    done = [r for r in rows if all(r.get(k) for k in ("plain", "again", "builds"))]
    if not done:
        return "no question was answered in all three ways"
    changed = [r for r in done if r["builds"] not in (r["plain"], r["again"])]
    lines = [f"{len(done)} offers. The same question twice: {sum(r['plain'] != r['again'] for r in done)} different picks. "
             f"With the build's tiers: {len(changed)} differ from both answers."]
    for k in ("plain", "again", "builds"):
        tiers = [(cx.build_tier(r[k], r["build"]) or "?")[0] for r in done if r[k] != "skip"]
        lines.append(f"  {k:6s} skipped {len(done) - len(tiers)}, took " + ", ".join(f"{t} {tiers.count(t)}" for t in "SABCD?"))
    for r in changed:
        said = [f"{n} ({(cx.build_tier(n, r['build']) or '-')[0]})" for n in (r["plain"], r["builds"])]
        lines.append(f"  {r['build']}, offered {', '.join(r['offers'])}: {said[0]} -> {said[1]}: {r['builds_why']}")
    return "\n".join(lines)


def ask(prompt: str, system: str = PICK_SYSTEM) -> tuple[str | None, str]:
    ans = llm.ask(system, prompt, kind="pick replay", careful=False)
    if not isinstance(ans, dict):
        return None, ""
    pick, names = str(ans.get("pick", "")).strip(), offered(prompt)
    if pick.lower() == "skip":
        return "skip", str(ans.get("reason", ""))
    return next((n for n in names if n.lower() == pick.lower()), None), str(ans.get("reason", ""))


def stop(*_):
    raise KeyboardInterrupt


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=9)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--builds", action="store_true")
    args = ap.parse_args()
    if args.builds and not cx._build_tiers():
        raise SystemExit("context/ironclad_build_tiers.json is missing")
    if not args.builds and not cx.pick_rate("Inflame"):
        raise SystemExit("context/ironclad_pick_rates.json is missing")
    if trouble := llm.problem():
        raise SystemExit(trouble)
    lines = (DATA / "llm_history_all.jsonl").read_text(encoding="utf-8").splitlines()
    todo = questions([json.loads(l) for l in lines if l.strip()], args.builds)[:args.n]
    out = DATA / ("pickreplay_builds.json" if args.builds else "pickreplay.json")
    llm.DATA = Path(tempfile.mkdtemp())  # keep these questions out of the dashboard's list
    llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"
    signal.signal(signal.SIGTERM, stop)
    end, rows = time.time() + args.minutes * 60, []
    llm.warm_up()
    try:
        for p in todo:
            if time.time() + 45 > end:
                print("time is up", flush=True)
                break
            build = re.search(r"Current build: ([^\n(]*)", p)
            row = {"offers": offered(p), "build": build_of(p) if args.builds else build.group(1).strip() if build else ""}
            third = ("builds", with_build_tiers(p), PICK_SYSTEM) if args.builds else ("rates", with_rates(p), PICK_SYSTEM_RATES)
            for k, q, s in (("plain", p, PICK_SYSTEM), ("again", p, PICK_SYSTEM), third):
                row[k], row[k + "_why"] = ask(q, s)
            rows.append(row)
            out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
            print(f"{', '.join(row['offers'])}: {row['plain']} / {row['again']} / {row[third[0]]}", flush=True)
    except KeyboardInterrupt:
        print("stopped early", flush=True)
    print("\n" + (builds_summary if args.builds else summary)(rows))


if __name__ == "__main__":
    main()
