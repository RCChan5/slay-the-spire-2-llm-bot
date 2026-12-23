"""How long Qwen4 takes for its fight questions, from the logs, and what a shorter limit would save and lose.

    python -m tools.thinkreport logs/A.jsonl [logs/B.jsonl ...]     # one table for all files together
    python -m tools.thinkreport --until 2026-12-23T13:50 logs/...   # leaves out what came later

Only real questions count: a card that follows an earlier plan has the seconds of the last question in older logs.
"""

import argparse
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

LIMITS = (6, 8, 10, 12, 15)


def questions(files, until="") -> list[dict]:
    out = []
    for f in files:
        for line in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            if '"llm_fight"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if (r.get("kind") == "llm_fight" and r.get("source") != "llm plan" and r.get("seconds")
                    and (not until or r.get("t", "") < until)):
                out.append(r)
    return out


def limit_cost(seconds: list[float], limit: float) -> tuple[float, int]:
    """Seconds saved, and answers lost, if waiting ended at a limit. What runs to the end now has no answer anyway."""
    return sum(max(0, s - limit) for s in seconds), sum(limit < s < 19.9 for s in seconds)


def line(what, rs):
    s = sorted(r["seconds"] for r in rs)
    long = [r for r in rs if r["seconds"] >= 15]
    print(f"{what[:38]:38} {len(rs):4}  mean {statistics.mean(s):5.1f}  median {s[len(s) // 2]:5.1f}  "
          f"90% {s[int(0.9 * (len(s) - 1))]:5.1f}  15 s or more {len(long):3} ({100 * len(long) / len(rs):.0f}%)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--until", default="")
    args = ap.parse_args()
    rs = questions(args.files, args.until)
    if not rs:
        raise SystemExit("no fight questions in these logs")
    line("all questions", rs)
    print("\nanswered by:", ", ".join(f"{k} {n}" for k, n in Counter(r["source"] for r in rs).most_common()))
    print("errors:", ", ".join(f"{k} {n}" for k, n in Counter(r["error"][:50] for r in rs if r.get("error")).most_common(6)) or "none")

    print("\nby length of the question (tokens):")
    known = [r for r in rs if r.get("prompt_tokens")]  # not known when it ran out of time
    for a, b in ((0, 2000), (2000, 3000), (3000, 4000), (4000, 5000), (5000, 7000), (7000, 99999)):
        if part := [r for r in known if a <= r["prompt_tokens"] < b]:
            line(f"  {a} to {b}", part)
    print("\nby enemies, the slowest first:")
    by = defaultdict(list)
    for r in rs:
        by[", ".join(sorted(r.get("enemies") or [])) or "?"].append(r)
    for k, part in sorted(by.items(), key=lambda kv: -sum(r["seconds"] for r in kv[1]))[:12]:
        line("  " + k, part)
    if wrote := [r for r in rs if r.get("wrote")]:
        print("\ntokens written, tokens a second after the first, seconds to the first, seconds to load:")
        for what, part in (("  under 15 s", [r for r in wrote if r["seconds"] < 15]), ("  15 s or more", [r for r in wrote if r["seconds"] >= 15])):
            if part:
                print(f"{what:16} {len(part):4}  {statistics.median(r['wrote'] for r in part):6.0f}"
                      f"  {statistics.median(r['wrote'] / max(0.1, r['seconds'] - r['first']) for r in part):6.0f}"
                      f"  {statistics.median(r['first'] for r in part):6.2f}  {statistics.median(r['load'] for r in part):6.2f}")
    secs = [r["seconds"] for r in rs]
    print("\nif waiting ended earlier (the simulator's plan is played instead):")
    for limit in LIMITS:
        saved, lost = limit_cost(secs, limit)
        print(f"  {limit:2} s: {saved / len(rs):4.1f} s less a question on average, {lost} answers lost ({100 * lost / len(rs):.0f}%)")


if __name__ == "__main__":
    main()
