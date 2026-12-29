"""Learned rules that proved themselves become permanent: the reviews after later runs can no longer reword or drop them.

After every run review.py asks the LLM which stored rules the run's lessons say again and which they contradict. The runs are
kept for each rule in context/learned_rules/evidence.json. A rule moves under "## Permanent" in its file when
- the lessons of BACKED different runs said it, each time with a line of the run's story that shows why (the review sees the
  rules and likes to repeat them: it told the bot not to leave energy unspent after a turn that ended with 0 energy), and at least RATIO times as many as said the opposite,
- the runs since it was written did not end clearly earlier than the runs before it (data/runs.jsonl), and
- it fits the player's guides and own rules. The reviews said several things again and again that do not: commit early, rest
  only under 40% HP (the player's rule is 75%), a Block card before an AoE card. A rule to commit early or to rest at another
  HP is refused here; about the others the LLM is asked once, with the guides, and only a clear yes counts.
At most one rule per list and run, and at most MOST of a list, so that there is room to learn. Repetition is no proof: the
same LLM writes the lessons. So a permanent rule goes back on trial when AGAINST runs contradict it and fewer back it
meanwhile. The user can move, edit or delete lines by hand: the headings in the file decide.

    python -m stsbot.permanent                 # the rules with their evidence
    python -m stsbot.permanent --add FILE      # make rules permanent by hand: {"general": {"<rule>": ["<run>", ...]}, "Strength": ...,
                                               # "refused": {"general": {"<rule>": "<why it never may be>"}},
                                               # "dropped": {"general": ["<rule>", ...]}}: taken out of the list
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

from . import ideas, llm, runlog
from .campfire import REST_BELOW

BACKED = 4
RATIO = 3
AGAINST = 3
MOST_GENERAL, MOST_BUILD = 8, 5  # of review.MAX_RULES and review.BUILD_RULES
RUNS_SINCE = 4  # so many finished runs with the rule before their floors are compared with the RUNS_BEFORE runs before it
RUNS_BEFORE = 20
FLOORS_WORSE = 3
PERMANENT, TRIAL = "## Permanent", "## On trial"
RESTS = re.compile(r"\b(?:rest|heal|smith|upgrade)\w*\b", re.I)
PERCENT = re.compile(r"(\d+)\s*%")
OPTIONS = {**llm.OPTIONS, "num_predict": 600}
EARLY = re.compile(r"\bcommit\w*\b[^.;]*\b(?:early|by (?:floor|act)|floors? \d)", re.I)

SYSTEM = """You compare a bot's rules for Slay the Spire 2 with the lessons from the run that just ended. For each rule decide
whether a lesson says the same thing, says the opposite, or neither.
"backed": the rules that a lesson clearly says again in other words, about the same situation, AND that this run put to the
test: a line of the run's story shows a moment where breaking the rule cost something or following it helped. Give the
number of that line. The lesson alone is no proof, as its writer had read the rules. Without such a line leave the rule out.
"against": the numbers of the rules that a lesson contradicts, so that the bot could not follow both.
A rule that no lesson is about goes in neither list. Most rules usually go in neither.

Reply with JSON only: {"backed": [{"rule": <number>, "line": <number of the story's line>}, ...], "against": [<number>, ...]}"""
ENERGY = re.compile(r"\bunspent energy\b", re.I)  # the story says when that happened (review.unspent), so the LLM isn't believed


GUIDE_SYSTEM = """A bot plays Slay the Spire 2 by its player's guides. A rule it learned by itself is about to become permanent.
Compare it with every line of the guides that is about the same thing. It does not fit when a guide says otherwise: another
order (which card to take, upgrade or remove first), another number, another time, or a card or play that a guide advises
against. Where the player's own rules and the guides differ, the player's own rules count. A rule about something the
guides do not mention fits.

Reply with JSON only: {"line": "<the guide's line that comes closest, or empty>", "fits": true or false, "why": "<one short sentence>"}"""
OWN_RULES = f"""- At campfires, rest below {REST_BELOW:.0%} of max HP and upgrade above it.
- Commit to a build only once its "Commit when" line is met, never by a deadline.
- With energy left and enough Block, play Powers first, above all early in a fight."""


def _review():
    from . import review  # it imports this module
    return review


def _key(build: str | None) -> str:
    return build or "general"


def most(build: str | None) -> int:
    return MOST_BUILD if build else MOST_GENERAL


def rules(build: str | None = None) -> list[str]:
    """The permanent rules in this build's file, or in the general one; none while the switch is off."""
    return marked(build) if ideas.on("permanent") else []


def marked(build: str | None = None) -> list[str]:
    """The rules under the heading, whatever the switch says."""
    try:
        text = _review().rules_file(build).read_text(encoding="utf-8")
    except OSError:
        return []
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("#"):
            inside = line.strip() == PERMANENT
        elif inside and line.startswith("- ") and line[2:].strip():
            out.append(line[2:].strip())
    return out


def keep(new: list[str], build: str | None = None) -> list[str]:
    """The list with every permanent rule in it, word for word and first."""
    fixed = rules(build)
    return fixed + [r for r in new if r not in fixed]


def text(kept: list[str], fixed: list[str]) -> str:
    """The rules as lines for the file; with headings once any is permanent."""
    def lines(rs):
        return "\n".join(f"- {r}" for r in rs)
    first = [r for r in fixed if r in kept]
    if not first:
        return lines(kept)
    return f"{PERMANENT}\n\n{lines(first)}\n\n{TRIAL}\n\n{lines([r for r in kept if r not in first])}".rstrip()


# ---------- evidence
def _file() -> Path:
    return _review().RULES_DIR / "evidence.json"


def evidence() -> dict:
    try:
        got = json.loads(_file().read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(ev: dict) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(ev, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def judge(asked: list[str], lessons: list[str], story: str) -> tuple[set[str], set[str]]:
    """(the rules the lessons say again and the run's story bears out, those the lessons contradict)"""
    if not asked or not lessons:
        return set(), set()
    told = [x.strip() for x in story.splitlines() if x.strip()]
    ans = llm.ask(SYSTEM, "The run's story:\n" + "\n".join(f"[{n}] {x}" for n, x in enumerate(told, 1)) + "\n\nRules:\n" + "\n".join(f"{n}. {r}" for n, r in enumerate(asked, 1))
                  + "\n\nLessons from the run:\n" + "\n".join(f"- {x}" for x in lessons), kind="rule evidence", options=OPTIONS)

    def listed(key):
        got = ans.get(key) if isinstance(ans, dict) else None
        return got if isinstance(got, list) else []

    def among(n, of):
        return type(n) is int and 0 < n <= len(of)
    against = {asked[n - 1] for n in listed("against") if among(n, asked)}
    backed = {asked[x["rule"] - 1] for x in listed("backed") if isinstance(x, dict) and among(x.get("rule"), asked)
              and among(x.get("line"), told)}
    if not any(_review().UNSPENT in x for x in told):
        backed = {r for r in backed if not ENERGY.search(r)}
    return backed - against, against - backed  # in both lists: the answer says nothing


def runs_got_worse(since: str, build: str | None = None) -> bool:
    """Whether the runs since then ended clearly earlier than those before; for a build only its own runs count."""
    done = [r for r in runlog.load() if r.get("t") and isinstance(r.get("floor"), int)
            and (not build or str(r.get("build", "")).lower() == build.lower())]
    before = [r["floor"] for r in done if r["t"] < since][-RUNS_BEFORE:]
    after = [r["floor"] for r in done if r["t"] >= since]
    return bool(before) and len(after) >= RUNS_SINCE and sum(after) / len(after) < sum(before) / len(before) - FLOORS_WORSE


def known_problem(rule: str) -> str:
    """Why the rule surely goes against the player's own rules, without asking the LLM; "" if it does not."""
    if EARLY.search(rule):
        return "the player commits only once the build's \"Commit when\" line is met"
    if RESTS.search(rule) and "HP" in rule and any(int(p) != round(REST_BELOW * 100) for p in PERCENT.findall(rule)):
        return f"the player's rule is to rest below {REST_BELOW:.0%} HP"
    return ""


def refused(build: str | None = None) -> list[str]:
    """Rules that were found to go against the player's guides: a review may not write them again."""
    lists = evidence()
    return [r for k in dict.fromkeys(("general", _key(build))) for r, e in lists.get(k, {}).items() if e.get("refused")]


def guide_problem(rule: str, build: str | None = None) -> str | None:
    """Why the rule goes against the player's guides or own rules; "" if it fits, None if the LLM gave no usable answer."""
    if why := known_problem(rule):
        return why
    from . import context as cx
    guides = cx.overview_text() + ("\n\n" + cx.build_guide(build) if build else "")
    if not guides.strip():
        return None
    ans = llm.ask(GUIDE_SYSTEM, f"The player's own rules:\n{OWN_RULES}\n\nThe guides:\n{guides}\n\nThe learned rule"
                  + (f" (for the {build} build)" if build else "") + f":\n{rule}", kind="rule against guide", options=OPTIONS)
    if not isinstance(ans, dict) or type(ans.get("fits")) is not bool:
        return None
    return "" if ans["fits"] else str(ans.get("why") or "it goes against the guide")


def earned(rule: str, e: dict, build: str | None = None) -> bool:
    return (len(e["backed"]) >= BACKED and len(e["backed"]) >= RATIO * len(e["against"])
            and not runs_got_worse(e["since"], build))


def refuted(e: dict) -> bool:
    last = sorted(e["against"])[-AGAINST:]
    return len(last) == AGAINST and sum(run >= last[0] for run in e["backed"]) < AGAINST


def after_run(run: str, lessons: list[str], old: dict, new: dict, story: str) -> tuple[dict, list[str]]:
    """Counts what this run says about the rules it was played with (old), and settles which of the new lists' rules are
    permanent. run: when it began, so that a second review of one run counts once. Both dicts: build or None -> rules.
    Returns (build or None -> its permanent rules, what changed)."""
    fixed = {b: [r for r in marked(b) if r in new[b]] for b in new}
    if not ideas.on("permanent"):
        return fixed, []
    backed, against = judge(list(dict.fromkeys(r for b in new for r in old.get(b, []))), lessons, story)
    ev, notes = evidence(), []
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    for b, kept in new.items():
        had = ev.get(_key(b), {})
        mine = ev[_key(b)] = {r: had.get(r) or {"since": now, "backed": [], "against": []} for r in kept}
        mine |= {r: e for r, e in had.items() if e.get("refused") and r not in mine}  # stays known when it left the list
        for r in kept:
            e = mine[r]
            if r not in old.get(b, []) or run in e["backed"] + e["against"]:
                continue
            if r in backed:
                e["backed"].append(run)
            elif r in against:
                e["against"].append(run)
        for r in [r for r in fixed[b] if refuted(mine[r])]:
            fixed[b].remove(r)
            mine[r]["backed"] = []  # it has to earn its place anew
            notes.append(f"On trial again: {r} ({AGAINST} runs spoke against it)")
        ready = [r for r in kept if r not in fixed[b] and not mine[r].get("refused") and earned(r, mine[r], b)]
        if ready and len(fixed[b]) < most(b):
            best = max(ready, key=lambda r: len(mine[r]["backed"]) - len(mine[r]["against"]))
            if (why := guide_problem(best, b)) is None:
                continue  # asked again after the next run
            if why:
                mine[best]["refused"] = why
                notes.append(f"Not permanent: {best} ({why})")
                continue
            fixed[b].append(best)
            notes.append(f"Permanent now: {best} (said again after {len(mine[best]['backed'])} runs)")
    _save(ev)
    return fixed, notes


def add(wanted: dict) -> list[str]:
    """Makes rules permanent by hand, with the runs that back them. A full list loses its last rules on trial."""
    review, ev, notes = _review(), evidence(), []
    for name, given in wanted.get("refused", {}).items():
        for r, why in given.items():
            new = {"since": time.strftime("%Y-%m-%dT%H:%M:%S"), "backed": [], "against": []}
            ev.setdefault(name, {}).setdefault(r, new)["refused"] = why
            notes.append(f"{name}: never permanent: {r} ({why})")
    gone = wanted.get("dropped", {})
    for name in dict.fromkeys([*wanted, *gone]):
        if name in ("refused", "dropped"):
            continue
        given = wanted.get(name, {})
        b = None if name == "general" else name
        have = [r for r in review.stored_rules(b) if r not in gone.get(name, [])]
        fixed = list(dict.fromkeys([r for r in rules(b) if r in have] + list(given)))
        if len(fixed) > most(b):
            notes.append(f"{name}: {len(fixed)} permanent rules are more than {most(b)}; nothing changed")
            continue
        kept = (fixed + [r for r in have if r not in fixed])[:review.BUILD_RULES if b else review.MAX_RULES]
        mine = ev.setdefault(_key(b), {})
        for r, runs in given.items():
            e = mine.setdefault(r, {"since": min(runs, default=time.strftime("%Y-%m-%dT%H:%M:%S")), "backed": [], "against": []})
            e["backed"] = sorted({*e["backed"], *runs})
        review.write_rules(kept, b, fixed)
        notes.append(f"{name}: {len(fixed)} permanent, {len(kept) - len(fixed)} on trial"
                     + "".join(f"\n  left out: {r}" for r in have if r not in kept))
    _save(ev)
    return notes


def main() -> None:
    if "--add" in sys.argv:
        print(*add(json.loads(Path(sys.argv[sys.argv.index("--add") + 1]).read_text(encoding="utf-8"))), sep="\n")
        return
    from . import context as cx
    ev = evidence()
    for b in [None] + cx.build_names():
        fixed = rules(b)
        for r in _review().stored_rules(b):
            e = ev.get(_key(b), {}).get(r, {"backed": [], "against": []})
            print(f"{_key(b):13} {'PERMANENT' if r in fixed else 'on trial':9} {len(e['backed']):2} for {len(e['against'])} against  {r}"
                  + (f"  (never permanent: {e['refused']})" if e.get("refused") else ""))


if __name__ == "__main__":
    main()
