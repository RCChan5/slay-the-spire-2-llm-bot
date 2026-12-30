"""How long Qwen4 takes for its fight questions, from the logs, and what a shorter limit would save and lose.

    python -m tools.thinkreport logs/A.jsonl [logs/B.jsonl ...]     # one table for all files together
    python -m tools.thinkreport --until 2026-12-23T13:50 logs/...   # leaves out what came later
    python -m tools.thinkreport --agree logs/...                     # how often Qwen4 plays what the simulator would

Only real questions count: a card that follows an earlier plan has the seconds of the last question in older logs.
"""

import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

LIMITS = (8, 10, 15, 20, 30, 45)


def questions(files, until="") -> list[dict]:
    out = []
    for f in files:
        for line in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            if '"llm_fight"' not in line and '"llm_potion"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if (r.get("kind") in ("llm_fight", "llm_potion") and r.get("source") != "llm plan" and r.get("seconds") and not r.get("sure")
                    and (not until or r.get("t", "") < until)):
                # a question asked twice: newer logs have both, each with its own seconds
                asks = r.get("asks") or []
                out += [{**r, **a, "source": "asked again" if a["refused"] else r["source"]} for a in asks] or [r]
    return out


def limit_cost(rs: list[dict], limit: float) -> tuple[float, int]:
    """Seconds saved, and answers lost, if waiting ended at a limit. What ran out of time has no answer anyway."""
    return sum(max(0, r["seconds"] - limit) for r in rs), sum(r["seconds"] > limit and not r.get("error") for r in rs)


STEP = re.compile(r" , |, end turn \(")


def first_step(plan: str) -> str:
    """The first card of a plan as the log describes it ("end turn" if there is none)."""
    return "end turn" if plan.startswith("End turn") else STEP.split(plan)[0].strip()


def agreement(files, until="") -> list[dict]:
    """Every answered question: {"first": the same first card, "same": the same cards (None in older logs), "lead", "behind",
    "seconds"}. Older logs have the simulator's plan in the lines before the answer."""
    out = []
    for f in files:
        sim = None
        for text in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(text)
            except ValueError:
                continue
            if until and r.get("t", "") >= until:
                break
            if r.get("kind") in ("combat", "lookahead"):
                sim = r.get("plan") or sim
            elif r.get("kind") == "llm_fight":
                if r.get("source") == "llm" and (plan := r.get("sim") or sim) and not r.get("potion"):
                    out.append({"first": first_step(plan) == r.get("choice"), "same": r.get("same"), "lead": r.get("lead"),
                                "behind": r.get("behind"), "seconds": r.get("seconds") or 0.0})
                sim = None
    return out


def print_agreement(rs):
    def row(what, part):
        if part:
            whole = [r["same"] for r in part if r["same"] is not None]
            print(f"{what:34} {len(part):4}  same first card {100 * sum(r['first'] for r in part) / len(part):3.0f}%  same cards "
                  + (f"{100 * sum(whole) / len(whole):3.0f}%" if whole else "  ?") + f"  {sum(r['seconds'] for r in part):6.0f} s waited")
    row("all answers of Qwen4", rs)
    row("simulator compared nothing", [r for r in rs if r["same"] is not None and r["lead"] is None])
    for a, b in ((-99, 0.5), (0.5, 1.5), (1.5, 3), (3, 6), (6, 999)):
        row(f"simulator's lead {max(a, 0)} to {b} HP" if b < 999 else f"simulator's lead {a} HP or more",
            [r for r in rs if r["lead"] is not None and a <= r["lead"] < b])
    if off := [r["behind"] for r in rs if r["same"] is False and r["behind"] is not None]:
        print(f"\nwhere Qwen4 chose another of the simulator's plans: {statistics.mean(off):.1f} HP worse on average by the "
              f"simulator's own count ({len(off)} times)")


def line(what, rs):
    s = sorted(r["seconds"] for r in rs)
    long = [r for r in rs if r["seconds"] >= 15]
    print(f"{what[:38]:38} {len(rs):4}  mean {statistics.mean(s):5.1f}  median {s[len(s) // 2]:5.1f}  "
          f"90% {s[int(0.9 * len(s))]:5.1f}  15 s or more {len(long):3} ({100 * len(long) / len(rs):.0f}%)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--until", default="")
    ap.add_argument("--agree", action="store_true", help="only this: Qwen4's answers beside the simulator's plans")
    args = ap.parse_args()
    if args.agree:
        return print_agreement(agreement(args.files, args.until))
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
    print("\nif waiting ended earlier (the simulator's plan is played instead):")
    for limit in LIMITS:
        saved, lost = limit_cost(rs, limit)
        print(f"  {limit:2} s: {saved / len(rs):4.1f} s less a question on average, {lost} answers lost ({100 * lost / len(rs):.0f}%)")


if __name__ == "__main__":
    main()
