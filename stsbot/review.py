"""After a run ends (death or win): turn the run's log into a short story, let the local LLM find the
mistakes and what worked, append that to context/what_i_learned.md, and rewrite the learned rules in
context/learned_rules/: general.md (any deck) and one file per build, named like the build's guide in
context/builds/. A decision gets MAX_RULES of them: the committed build's own rules first, then general ones;
general ones only while no build is committed (see learned_rules and brain.rules_for).

    python -m stsbot.review            # review the last run in the logs now (also how the bot calls it)
    python -m stsbot.review --story    # only print the run story, no LLM

The full log is far too long for a local model, so code writes the story first: each fight with its enemies,
HP lost and the turns where more was lost than the plan predicted, the card picks and skips with their
reasons, campfires, events, potions, and what killed the bot.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import llm, permanent, rulecheck
from .events import option_hp_cost

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
CONTEXT = ROOT / "context"
LESSONS_FILE = CONTEXT / "what_i_learned.md"
RULES_DIR = CONTEXT / "learned_rules"
OLD_RULES_FILE = CONTEXT / "learned_rules.md"  # the single list used before; read until general.md exists
MAX_RULES = 15  # learned rules in each prompt; change only this number to feed more or fewer
BUILD_RULES = MAX_RULES * 2 // 3  # how many of them are the build's own; the rest is kept for general rules
STORY_CHARS = 9000  # what the story is cut to (the model's context is 8192 tokens, about 4 characters each)
REVIEW_OPTIONS = {**llm.OPTIONS, "num_predict": 1200}
FIX_TRIES = 2  # how often the LLM may correct a statement that the check proves wrong, before it is dropped
RULES_OPTIONS = {**llm.OPTIONS, "num_predict": 1800}  # two lists of rules

STATE = re.compile(r"turn (\d+)\s+HP (\d+)/(\d+) block (\d+)")
ENEMIES = re.compile(r"enemies \[(.*)\]")
NO_ANSWER = re.compile(r"^(no answer|not JSON)")
TAKE = re.compile(r"take (\d+) of (\d+)")
# Records from outside a fight: the next combat record after one is a new fight. All others may come in the middle of one
# (a list of those that may was forgotten when new kinds were logged, and run 22's 20 fights were told as 162).
BETWEEN_KINDS = {"new_run", "neow", "ancient", "map", "route", "boss", "drawing", "event", "shop", "bought", "remove", "treasure",
                 "card_choice", "llm_pick", "campfire", "potion_swap", "game_over"}


# ---------- reading the log
def load_records(days: int = 2) -> list[dict]:
    files = sorted(LOGS.glob("*.jsonl"))[-days:] if LOGS.exists() else []
    out = []
    for f in files:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def last_run(records: list[dict]) -> list[dict]:
    """The records of the last run: from the last new run start to the end (game over included)."""
    end = len(records)
    while end > 0 and records[end - 1].get("kind") in ("game_over", "pause", "resume", "stop", "note"):
        end -= 1
    while end < len(records) and records[end].get("kind") != "game_over":
        end += 1
    end = min(len(records), end + 1)
    start = 0
    for i in range(end - 1, -1, -1):
        r = records[i]
        if r.get("kind") == "new_run" or (r.get("kind") == "note" and str(r.get("note", "")).startswith("new run")):
            start = i
            break
    return records[start:end]


@dataclass
class Fight:
    floor: int | None = None
    enemies: str = ""
    names: list = field(default_factory=list)
    records: list = field(default_factory=list)


def split_fights(run: list[dict]) -> list[Fight]:
    fights: list[Fight] = []
    current: Fight | None = None
    aside: Fight | None = None  # the fight before what was read as an event
    turn = 0
    for r in run:
        k = r.get("kind")
        if k == "combat":
            m = STATE.search(r.get("state", ""))
            before, turn = turn, int(m.group(1)) if m else turn
            if aside and turn > 1 and turn >= before and r.get("floor") == aside.floor:
                current = aside  # a card on the screen, not an event: a review was told The Insatiable cost 0 HP
            aside = None
            if turn < before:
                current = None
            if current is None:
                current = Fight(floor=r.get("floor"))
                m = ENEMIES.search(r.get("state", ""))
                current.enemies = m.group(1) if m else ""
                fights.append(current)
            current.records.append(r)
        elif k in BETWEEN_KINDS:
            aside = (current or aside) if k == "event" else None
            current = None
        elif current is not None:
            current.records.append(r)
            if k == "llm_fight" and r.get("enemies") and not current.names:
                current.names = [n for n in r["enemies"] if n]
    return fights


def _turns(f: Fight) -> list[tuple[int, int, int, str]]:
    """(turn, hp at the first decision of the turn, hp at the last, the last plan) for each turn."""
    turns: dict[int, list] = {}
    for r in f.records:
        if r.get("kind") != "combat":
            continue
        m = STATE.search(r.get("state", ""))
        if not m:
            continue
        t, hp = int(m.group(1)), int(m.group(2))
        if t not in turns:
            turns[t] = [hp, hp, r.get("plan", "")]
        turns[t][1], turns[t][2] = hp, r.get("plan", "")
    return [(t, a, b, p) for t, (a, b, p) in sorted(turns.items())]


HAND = re.compile(r"energy (\d+)/\d+\s+hand \[(.*?)\]\s+enemies")
HAND_CARD = re.compile(r"\s*([^,(]+?)\((\d+)\)")
WASTED = 5  # HP lost, about what one Defend stops
UNSPENT = "energy unspent and"  # marks these lines in the story; permanent.judge looks for them


def unspent(f: Fight, turns: list, final_hp: int | None) -> list[str]:
    """The turns that ended with energy left, a playable block card in hand and HP lost: what the learned rule against unspent
    energy is about. Reviews repeated that rule after runs in which it never happened (20 votes, 6 real cases)."""
    from . import context as cx
    last = {int(m.group(1)): r for r in f.records if r.get("kind") == "combat" and (m := STATE.search(r.get("state", "")))}
    out = []
    for (t, _, hp, plan), after in zip(turns, [x[1] for x in turns[1:]] + [final_hp]):
        m = HAND.search(last[t].get("state", ""))
        if after is None or hp - after < WASTED or not m or not plan.strip().startswith("End turn"):
            continue
        energy = int(m.group(1))
        held = [n for n, cost in HAND_CARD.findall(m.group(2)) if int(cost) <= energy
                and re.search(r"\bBlock\b", (cx.card(n) or {}).get("text") or "")]
        if energy and held:
            out.append(f"  turn {t}: ended with {energy} {UNSPENT} {', '.join(held)} in hand, then lost {hp - after} HP")
    return out


def hp_losses(f: Fight, final_hp: int | None) -> list[int]:
    """The HP lost in the fight: in all, from start to end, and each single loss. What the last turn of a won fight cost is not
    in it."""
    seen = [int(m.group(2)) for r in f.records if r.get("kind") == "combat" and (m := STATE.search(r.get("state", "")))]
    seen += [final_hp] if final_hp is not None else []
    if not seen:
        return []
    drops = [a - b for a, b in zip(seen, seen[1:]) if a > b]
    return [sum(drops), seen[0] - seen[-1], *drops]


def fight_story(f: Fight, n: int, final_hp: int | None, is_last: bool) -> str:
    turns = _turns(f)
    if not turns:
        return ""
    start_hp, end_hp = turns[0][1], (final_hp if is_last and final_hp is not None else turns[-1][2])
    who = ", ".join(rulecheck.fight_names(f.names, f.records[0].get("state", ""))) if f.names else f.enemies
    head = f"Fight {n}" + (f" (floor {f.floor})" if f.floor else "") + f": {who}. "
    head += f"HP {start_hp} -> {end_hp} over {len(turns)} turn(s)."
    lines = [head]
    last_state = next((r.get("state", "") for r in reversed(f.records) if r.get("kind") == "combat"), "")
    m = ENEMIES.search(last_state)
    if m and m.group(1) != f.enemies:
        lines.append(f"  enemies at the last decision: {m.group(1)}")
    lost_all, pred_all = [], []
    for (t, a, b, plan), nxt in zip(turns, turns[1:] + [None]):
        after = nxt[1] if nxt else (final_hp if is_last else None)
        if after is not None:
            m = TAKE.search(plan)
            lost_all.append(str(max(0, b - after)))
            pred_all.append(m.group(1) if m else "?")
    if any(x != "0" for x in lost_all):
        lines.append(f"  HP lost each enemy turn: {', '.join(lost_all)} (the plans predicted {', '.join(pred_all)})")
    for (t, a, b, plan), nxt in zip(turns, turns[1:] + [None]):
        after = nxt[1] if nxt else (final_hp if is_last else None)
        if after is None:
            continue
        lost = b - after
        m = TAKE.search(plan)
        predicted = int(m.group(1)) if m else None
        if lost > 0 and (predicted is None or lost > predicted + 2):
            lines.append(f"  turn {t}: lost {lost} HP in the enemy turn"
                         + (f" (the plan predicted {predicted})" if predicted is not None else "")
                         + f". Last plan: {plan[:160]}")
    lines += unspent(f, turns, final_hp if is_last else None)
    plays = [r for r in f.records if r.get("kind") == "llm_fight"]
    sim = [str(r.get("error") or "") for r in plays if r.get("source") == "simulator"]
    slow = sum(1 for e in sim if NO_ANSWER.search(e))  # run 22's review made a rule against "illegal plays" of these
    if slow:
        lines.append(f"  the LLM's answer took too long or did not come {slow} time(s); the simulator played (no mistake)")
    if len(sim) > slow:
        lines.append(f"  the LLM gave no legal play {len(sim) - slow} time(s); the simulator played instead")
    failed = [r.get("card") for r in f.records if r.get("kind") == "play_failed"]
    if failed:
        lines.append(f"  cards that would not play: {', '.join(failed)}")
    drunk = [f"{r.get('potion')} ({r.get('why', '')[:80]})" for r in f.records if r.get("kind") == "potion"]
    if drunk:
        lines.append("  potions: " + "; ".join(drunk))
    if is_last and final_hp is not None and final_hp <= 0:
        last = next((r for r in reversed(f.records) if r.get("kind") == "combat"), None)
        if last:
            lines.append(f"  DIED here. Last state: {last.get('state', '')[:220]}")
            lines.append(f"  last plan: {last.get('plan', '')[:200]}")
        how = fight_death(f)
        if how:
            lines.append("  " + how.text)
    return "\n".join(lines)


def fight_death(f: Fight) -> rulecheck.Death | None:
    states = [(r.get("state", ""), r.get("plan", "")) for r in f.records if r.get("kind") == "combat"]
    names = rulecheck.fight_names(f.names, states[0][0]) if states else []
    return rulecheck.death(states, names, f.floor)


def event_death(run: list[dict]) -> dict | None:
    """The event that killed the player: the last thing before the end, and its picked option cost HP. (Run 12 died in
    a bath, and the review blamed the fight before it.)"""
    over = next((r for r in reversed(run) if r.get("kind") == "game_over"), {})
    last = next((r for r in reversed(run) if r.get("kind") in ("combat", "event")), {})
    if over.get("won") or over.get("hp") is None or last.get("kind") != "event":
        return None
    costs = [option_hp_cost(t) for n, t in rulecheck.real_options(last) if n == last.get("pick")]
    return last if costs and max(costs) > 0 and max(costs) >= over["hp"] else None


def event_story(r: dict) -> list[str]:
    """What was picked, apart from what was not: the LLM once blamed the picked option for the other one's HP cost."""
    options = rulecheck.real_options(r)
    if not options:
        return []  # a card on the screen, read as an event
    picked = [f"{n} ({t})" for n, t in options if n == r.get("pick")] or [str(r.get("pick"))]
    others = [f"{n} ({t})" for n, t in options if n != r.get("pick")]
    return [f"Event {r.get('title')}: picked {picked[0]}." + (f" NOT picked: {'; '.join(others)}." if others else "")]


SHORTER = 5


def shortened(part: str, step: int) -> str:
    """A part of the story (a line, or a whole fight) made shorter; "" leaves it out."""
    if step == 0:
        return "" if part.startswith("Map:") else part
    if step == 1:
        return re.sub(r"(Why: .{40}).+", r"\1...", part)
    if step == 2:
        return re.sub(r"(Last plan: .{60}).+", r"\1...", part)
    if step == 4:
        return re.sub(r" Why: .*", "", part)
    if not part.startswith("Fight") or "DIED" in part:  # the fight that killed stays as it is
        return part
    lines = [re.sub(r" Last plan: .*", "", x) for x in part.split("\n") if not x.startswith("  enemies at the last decision")]
    return "\n".join(re.sub(r" \([^;]*\)(?=;|$)", "", x) if x.startswith("  potions:") else x for x in lines)


def run_story(run: list[dict], deck: list[str] | None = None, build: str = "", won: bool | None = None) -> str:
    over = next((r for r in reversed(run) if r.get("kind") == "game_over"), None)
    final_hp = over.get("hp") if over else None
    floor = over.get("floor") if over else None
    if won is None:
        won = bool(over and over.get("won"))
    asc = next((r.get("ascension") for r in run if r.get("kind") == "new_run"), None)
    committed = next((r for r in run if r.get("kind") == "llm_pick" and r.get("committed_at")), None)
    if not build or build == "flexible":
        build = (f"{committed.get('build')} (committed on floor {committed.get('committed_at')})" if committed
                 else "flexible (never committed to a build)")
    out = [f"Result: {'WON' if won else 'DIED'}" + (f" on floor {floor}" if floor else "")
           + (f", ascension {asc}" if asc not in (None, "?") else "") + (f". Build: {build}." if build else ".")]
    if deck:
        out.append("Final deck: " + ", ".join(sorted(deck)))
    gone = [str(r.get("card")) for r in run if r.get("kind") == "remove"]
    out.append(f"Cards removed: {', '.join(gone) or 'none'}")  # up here, where the story is never cut
    fights, in_event = split_fights(run), event_death(run)
    fight_ids = {id(r): (i, f) for i, f in enumerate(fights) for r in f.records}
    told = set()
    n_fight = 0
    for r in run:
        k = r.get("kind")
        if id(r) in fight_ids:
            i, f = fight_ids[id(r)]
            if i not in told:
                told.add(i)
                n_fight += 1
                s = fight_story(f, n_fight, final_hp, i == len(fights) - 1 and not won and in_event is None)
                if s:
                    out.append(s)
            continue
        if k == "card_choice":
            offers = ", ".join(o.get("name", "?") for o in r.get("offers", []))
            out.append(f"Card reward (floor {r.get('floor')}): offered {offers}; took {r.get('pick') or 'nothing (skip)'}. "
                       f"Why: {str(r.get('why', ''))[:160]}")
        elif k == "llm_pick" and r.get("committed_at"):
            line = f"Build: {r.get('build')} (committed on floor {r.get('committed_at')})"
            if line not in out:
                out.append(line)
        elif k == "campfire":
            out.append(f"Campfire at HP {r.get('hp')}/{r.get('max_hp')}: {r.get('pick')}")
        elif k == "upgrade":
            out.append(f"Upgraded {r.get('card')}")
        elif k == "remove":
            out.append(f"Removed {r.get('card')}")
        elif k == "event":
            out += event_story(r)
            if r is in_event:
                out.append("  DIED here, in this event, from the HP this option cost. No fight killed the player.")
        elif k == "neow":
            out.append(f"Neow: picked {r.get('pick')}")
        elif k == "map" and r.get("choice"):
            out.append(f"Map: went to {r.get('choice')} ({str(r.get('why', ''))[:100]})")
    # A long run: the least important goes first, and only at the very end a piece of the run (run 22: all of act 2).
    for step in range(SHORTER):
        if len("\n".join(out)) > STORY_CHARS:
            out = [y for x in out if (y := shortened(x, step))]
    story = "\n".join(out)
    if len(story) > STORY_CHARS:  # keep the start (deck, build) and the end (the death)
        story = story[:STORY_CHARS // 3] + "\n[... middle of the run left out ...]\n" + story[-2 * STORY_CHARS // 3:]
    return story


# ---------- the LLM's review
REVIEW_SYSTEM = """You review a finished Slay the Spire 2 run that a bot played as the Ironclad. The bot reads the
screen; an LLM chooses card picks and the order of cards in fights, with a simulator's options to help.

Find what went wrong and what went right, from the run story below. Look at: card picks (off-build cards,
weak cards, skipping when the deck needed something), when and which build it committed to, fights where it
lost HP it could have blocked (turns where it lost more than the plan predicted), elite and boss fights,
campfire choices (rest or upgrade), potion use, and what killed it. Be concrete: name cards, enemies, floors.
A rule it already had is a lesson again only when this story shows
a moment where following or breaking it mattered: name that moment, or leave the rule out.
State only facts the story shows: do not invent builds, upgrades, relics or cards that are not in it. The line "How it
died" is certain: when it names a cause, one lesson must be about that. An
enemy whose Strength rises over the fight is scaling: the lesson there is usually to kill it faster. But an enemy with
Asleep (the Lagavulin Matriarch) wakes when it loses HP: attacking it on the first turns is a mistake, and the lesson is
to play Powers and draw while it sleeps.

Reply with JSON only:
{"summary": "<two sentences on what happened>",
 "mistakes": ["<a concrete mistake>", ...],
 "what_worked": ["<something that worked>", ...],
 "lessons": ["<a short rule to follow next time, written as an instruction>", ...]}
Give at most 5 of each. Lessons must fit the player's strategy in the play guide rules (stay flexible until the
deck holds what a build's "Commit when" line asks for, then stick with that build and skip cards that do not serve it):
a lesson against that strategy, such as committing early or by a certain floor, is wrong."""

RULES_SYSTEM = f"""You keep a bot's lists of the most important rules it has learned from playing Slay the Spire 2 as
the Ironclad: one general list for any deck, and one list for each build. You get the current lists and the lessons
from the run that just ended. Write the new lists: keep the rules that still matter, add the new lessons that matter
most, merge rules that say the same thing, drop vague ones. Copy a rule you keep word for word: rewording it loses the count
of the runs that proved it. Rules named as permanent always stay; write no rule that repeats or contradicts one.

Sort each rule into one list only. "build": it is about this build's cards, engine, upgrades, removals or how this
build wins and dies. "general": it helps any deck (HP, resting, elites, reading intents, one enemy's behaviour). Drop
rules about another build. Never keep a rule that goes against the player's own strategy in the play guide rules
(stay flexible until the deck holds what a build's "Commit when" line asks for, then stick with that build and skip
cards that do not serve it): drop any rule that says to commit early or by a certain floor. Leave out when to use potions: the bot has
its own potion rules. Each rule is one short instruction the bot can follow in a fight or a choice. At most
{MAX_RULES} general rules and {BUILD_RULES} build rules, the most important first.

Reply with JSON only: {{"general": ["<rule>", ...], "build": ["<rule>", ...]}}. Without a build, "build" is []."""


def rules_file(build: str | None = None) -> Path:
    """The file with this build's rules (named like its guide in context/builds/), or general.md without a build."""
    if not build:
        return RULES_DIR / "general.md"
    from . import context as cx
    known = cx.find_build(build)
    stem = cx.build_files()[known].stem if known else re.sub(r"[^a-z0-9]+", "_", build.lower()).strip("_")
    return RULES_DIR / f"{stem}.md"


def stored_rules(build: str | None = None) -> list[str]:
    """Every rule in this build's file, or in the general one."""
    p = rules_file(build)
    if not build and not p.exists():
        p = OLD_RULES_FILE
    try:
        return [l[2:].strip() for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("- ") and l[2:].strip()]
    except OSError:
        return []


# What a rule is about, by its words. A rule can be about several kinds of decision; one that fits none goes to all.
ABOUT = {
    "fight": r"\b(energy|intents?|end (a|the|your) turn|this turn|that turn|turns? when|block (big|the big|first|before)|"
             r"kill (scaling|the|it|enem)|play (draw|block|powers?)|before attacking|before spending|blocking|explodes|"
             r"trading turns|paying HP|focus)\b",
    "cards": r"\b(pick|take|skip|commit|draft|deck|card reward|cards? that|pair|build-defining|payoff|finisher|offers?|"
             r"cut|feed)\b",
    "campfire": r"\b(rest|upgrade|upgrading|smith|heal)\b",
    "route": r"\b(elites?|events?|rest|heal|entering|route|campfire)\b",
    "shop": r"\b(shops?|gold|removals?|remove|cut|relics?|curses|take|skip|draft)\b",
    "event": r"\b(events?|HP-costing|relics?|remove|heal)\b",
}


def rule_kinds(rule: str) -> set[str]:
    return {k for k, words in ABOUT.items() if re.search(words, rule, re.I)}


def fits(rule: str, about: str, enemies: list[str] | tuple = ()) -> bool:
    """Whether the rule helps with this kind of decision. In a fight, a rule that starts with an enemy's name is only
    for that enemy."""
    kinds = rule_kinds(rule)
    if kinds and about not in kinds:
        return False
    if about == "fight" and enemies:
        from . import context as cx
        first = next((m for m in cx.monster_names() if rule.lower().startswith(m.lower())), None)
        return first is None or first in enemies
    return True


def learned_rules(build: str | None = None, about: str | None = None, enemies: list[str] | tuple = ()) -> list[str]:
    """The MAX_RULES rules for a prompt: the build's own first, then general ones. General rules keep their places
    unless there are too few of them. about: a key of ABOUT, for only the rules that fit that decision."""
    from . import ideas
    own = stored_rules(build) if build else []
    general = [r for r in stored_rules() if r not in own]
    if about and ideas.on("rules"):
        own, general = ([r for r in rules if fits(r, about, enemies)] for rules in (own, general))
    own = own[:max(BUILD_RULES, MAX_RULES - len(general))]
    return (own + general)[:MAX_RULES]


def _clean(t) -> str:
    return str(t).replace(" \u2014 ", ": ").replace("\u2014", ", ").strip()


def _strs(x) -> list[str]:
    return [_clean(v) for v in x if _clean(v)][:5] if isinstance(x, list) else []


def review(story: str, won: bool, floor: int | None, build: str | None) -> dict | None:
    guide = ""
    from . import context as cx
    if cx.available():
        guide = cx.bot_rules()
    user = (f"The bot's play guide rules:\n{guide}\n\n" if guide else "") + "Run story:\n" + story
    rules = learned_rules(build)
    if rules:
        user += "\n\nRules it already had from earlier runs:\n" + "\n".join(f"- {r}" for r in rules)
    ans = llm.ask(REVIEW_SYSTEM, user, kind="run review", options=REVIEW_OPTIONS)
    if not isinstance(ans, dict):  # empty (run 15), most likely as thinking used up the room: once more, with more of it
        ans = llm.ask(REVIEW_SYSTEM, user, kind="run review, again",
                      options={**REVIEW_OPTIONS, "num_predict": 4000})
    if not isinstance(ans, dict):
        return None
    out = {k: _strs(ans.get(k)) for k in ("mistakes", "what_worked", "lessons")}
    out["summary"] = _clean(ans.get("summary", ""))
    return out


def _no_potions(texts: list[str], keep=()) -> list[str]:
    """Without what is about potions: the user set those rules (potions.py), and the LLM's lessons went against them."""
    return [t for t in texts if t in keep or not re.search(r"\bpotions?\b", t, re.I)]


CHANGES = 2  # so many rules of a list one run may add


SMALL_WORDS = {"the", "and", "for", "with", "that", "before", "after", "your", "you", "once", "are", "its", "one", "only", "not",
               "then", "this", "like", "them", "from", "than"}


def same_rule(a: str, b: str) -> bool:
    """Whether one of the rules says nearly nothing that the other does not."""
    x, y = (set(re.findall(r"[a-z]{3,}", r.lower())) - SMALL_WORDS for r in (a, b))
    return min(len(x), len(y)) >= 5 and len(x & y) >= 0.8 * min(len(x), len(y))


def slowly(old: list[str], new: list[str], most: int) -> list[str]:
    """The list with at most CHANGES new rules added at its end. The old ones stay; only in a full list the least important of
    those that the review left out make room. In a few days the reviews of lost runs had turned "take cards that fill a gap" and
    "spend the gold in act 1" into their opposites (2026-12-29)."""
    added = []
    for r in new:
        if r not in old and len(added) < CHANGES and not any(same_rule(r, o) for o in old + added):
            added.append(r)
    left_out = [r for r in old if r not in new]
    n = min(len(left_out), max(0, len(old) + len(added) - most))
    out = set(left_out[len(left_out) - n:])
    return ([r for r in old if r not in out] + added)[:most]


def update_rules(lessons: list[str], build: str | None = None) -> dict[str | None, list[str]]:
    """The new general list (key None) and, with a build, that build's list."""
    old = {None: stored_rules()}
    if build:
        old[build] = stored_rules(build)
    lessons = _no_potions(lessons)
    if not lessons:
        return old
    from . import context as cx
    guide = cx.bot_rules() if cx.available() else ""

    fixed = [r for b in old for r in permanent.rules(b)]
    never = [r for r in permanent.refused(build) if not any(r in rules for rules in old.values())]

    def bullets(rules):
        return "\n".join(f"- {r}" for r in rules) if rules else "(none yet)"
    user = ((f"The player's play guide rules (the strategy to keep):\n{guide}\n\n" if guide else "")
            + f"Build of the run: {build or 'none (never committed)'}\n\nCurrent general rules:\n{bullets(old[None])}"
            + (f"\n\nCurrent rules for the {build} build:\n{bullets(old[build])}" if build else "")
            + (f"\n\nPermanent rules (they stay as they are):\n{bullets(fixed)}" if fixed else "")
            + (f"\n\nAgainst the player's strategy (never write these, in any words):\n{bullets(never)}" if never else "")
            + "\n\nLessons from the run that just ended:\n" + bullets(lessons))
    ans = llm.ask(RULES_SYSTEM, user, kind="rules update", options=RULES_OPTIONS)
    new = {}
    for b, key in ((None, "general"), (build, "build"))[:len(old)]:
        got = ans.get(key) if isinstance(ans, dict) else None
        new[b] = _no_potions([_clean(r) for r in got if _clean(r)], old[b]) if isinstance(got, list) else []
    if not any(new.values()):
        # No usable answer: the rules stay. Unweighed lessons came in here twice, against the guide (2026-12-30);
        # they are in what_i_learned.md all the same.
        new = {b: list(r) for b, r in old.items()}
    new = {b: [r for r in rules if r in old[b] or not (r in never or permanent.known_problem(r))] for b, rules in new.items()}
    for b, rules in new.items():
        if rules and rules_file(b).exists():  # not when the old single list is sorted
            always = permanent.rules(b)
            rules = [r for r in rules if r in old[b] or not any(same_rule(r, o) for o in always)]
            new[b] = always + slowly([r for r in old[b] if r not in always], [r for r in rules if r not in always],
                                     (BUILD_RULES if b else MAX_RULES) - len(always))
    # an empty list in a usable answer never wipes the rules already there
    return {b: permanent.keep(r or old[b], b)[:BUILD_RULES if b else MAX_RULES] for b, r in new.items()}


FIX_SYSTEM = """You correct statements about a finished Slay the Spire 2 run. Each statement below is wrong, and the fact
that proves it is given. Rewrite each one so that it agrees with the fact and still helps the bot, in one short
sentence. If nothing useful is left, answer "" for it.

Reply with JSON only: {"fixed": ["<statement 1 corrected, or empty>", ...]}, in the same order."""


def checked(texts: list[str], f: rulecheck.Facts, build: str | None = None, keep=()) -> tuple[list[str], list[str]]:
    """(the statements that hold up against the facts, what was done about the others). A wrong one goes back to the
    LLM with the fact, and is dropped if it stays wrong. Statements in keep are not checked: rules that were already
    in the file may be the user's own."""
    good = list(texts)
    first = {i: (t, p) for i, t in enumerate(texts) if t not in keep and (p := rulecheck.problems(t, f, build))}
    wrong = dict(first)
    for _ in range(FIX_TRIES):
        if not wrong:
            break
        ask = "\n".join(f"{n}. {t}\n   FACT: {'; '.join(p)}" for n, (t, p) in enumerate(wrong.values(), 1))
        ans = llm.ask(FIX_SYSTEM, ask, kind="rule check", options=REVIEW_OPTIONS)
        fixed = ans.get("fixed") if isinstance(ans, dict) else None
        if not isinstance(fixed, list) or len(fixed) != len(wrong):
            continue
        for i, new in zip(list(wrong), fixed):
            new = _clean(new) if isinstance(new, str) else ""
            p = rulecheck.problems(new, f, build)
            if p:
                wrong[i] = (new, p)
            else:
                good[i] = new
                del wrong[i]
    for i in wrong:
        good[i] = ""
    notes = [(f"Corrected: {t}" if good[i] else f"Dropped: {t}") + f" (wrong: {'; '.join(p)})" for i, (t, p) in first.items()]
    return list(dict.fromkeys(t for t in good if t)), notes


def write_lessons(r: dict, won: bool, floor: int | None, build: str, asc) -> None:
    CONTEXT.mkdir(exist_ok=True)
    new = not LESSONS_FILE.exists()
    head = (f"## {time.strftime('%Y-%m-%d %H:%M')}: {'won' if won else 'died'}"
            + (f" on floor {floor}" if floor else "") + (f", {build}" if build and build != "flexible" else "")
            + (f", ascension {asc}" if asc not in (None, "?", "") else ""))
    parts = [head, ""]
    if r.get("summary"):
        parts += [r["summary"], ""]
    for title, key in (("Mistakes", "mistakes"), ("What worked", "what_worked"), ("Lessons", "lessons"),
                       ("Checked against the log and card data", "checked")):
        if r.get(key):
            parts.append(f"**{title}**")
            parts += [f"- {x}" for x in r[key]]
            parts.append("")
    with LESSONS_FILE.open("a", encoding="utf-8") as f:
        if new:
            f.write("# What I learned\n\nWritten by the bot's local LLM after each run (death or win), newest at the "
                    "bottom. The top rules it keeps from these are in learned_rules/ and go into its prompts.\n\n")
        f.write("\n".join(parts) + "\n")


def write_rules(rules: list[str], build: str | None = None, fixed: list[str] | None = None) -> None:
    """fixed: the permanent ones among them; without it those that were permanent before."""
    p = rules_file(build)
    fixed = permanent.marked(build) if fixed is None else fixed
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():  # so that it can be seen when a rule came or went
        before = p.parent / "before"
        before.mkdir(exist_ok=True)
        (before / f"{p.stem}-{time.strftime('%Y%m%d-%H%M%S')}.md").write_bytes(p.read_bytes())
    head = (f"# Rules learned for the {build} build\n\nUsed once the deck commits to this build, before the general rules."
            if build else "# Rules learned for any deck\n\nUsed in every decision; a committed build's own rules come first.")
    p.write_text(f"{head} Rewritten by the bot after a run, from what_i_learned.md, the most important first. Edit or "
                 "delete freely.\n\n" + permanent.text(rules, fixed) + "\n", encoding="utf-8")


def run_build(run: list[dict], build: str = "") -> str | None:
    """The build a run was going for, by its name in context/builds: the given one, else the one the log committed to."""
    if not build or build == "flexible":
        build = next((r.get("build") for r in reversed(run) if r.get("kind") == "llm_pick" and r.get("committed_at")), "")
    if not build or build == "flexible":
        return None
    from . import context as cx
    return cx.find_build(build) or build


def review_last_run(deck: list[str] | None = None, build: str = "", won: bool | None = None,
                    say=print, previous: bool = False, tell=None) -> bool:
    """The whole step: story, review, lessons file, rules file. True if lessons were written.
    tell: gets what was learned, as a dict, once it is written (livelog.LiveLog.lessons).
    previous=True reviews the run before the newest start (a new run already began)."""
    records = load_records()
    if previous:
        starts = [i for i, r in enumerate(records) if r.get("kind") == "new_run"]
        if starts:
            records = records[:starts[-1]]
    run = last_run(records)
    if not run:
        say("review: no run found in the logs")
        return False
    over = next((r for r in reversed(run) if r.get("kind") == "game_over"), {})
    if won is None:
        won = bool(over.get("won"))
    floor = over.get("floor")
    asc = next((r.get("ascension") for r in run if r.get("kind") == "new_run"), None)
    story = run_story(run, deck, build, won)
    say(f"review: reading the run ({len(run)} log records, story of {len(story)} characters)")
    t = time.time()
    committed = run_build(run, build)
    r = review(story, won, floor, committed)
    if r is None:
        say(f"review: the LLM gave no answer ({llm.last['error'] or 'unreadable'}); nothing written")
        return False
    known = rulecheck.facts(load_records(days=1000))
    r["checked"] = []
    fights = split_fights(run)
    of_run = replace(known, fights=[(f.floor, rulecheck.fight_names(f.names, f.records[0].get("state", "")),
                                     hp_losses(f, over.get("hp") if f is fights[-1] and not won else None)) for f in fights])
    for key in ("mistakes", "what_worked", "lessons"):
        r[key], notes = checked(r.get(key, []), of_run, committed)
        r["checked"] += notes
    in_event = event_death(run)
    how = fight_death(fights[-1]) if fights and not won and over.get("hp") == 0 and in_event is None else None
    if in_event and not any(str(in_event.get("title")).lower() in x.lower() for x in r["lessons"]):
        r["lessons"].insert(0, f"In the event {in_event.get('title')}, take an option that costs HP once at most, then leave: "
                               f"picking {in_event.get('pick')} again and again killed the player.")
    if how and how.lesson and not rulecheck.mentions(r["lessons"], how.enemies):
        r["lessons"].insert(0, how.lesson)
        r["checked"].append(f"Added: {how.lesson} (the review left out how the bot died)")
    old = {None: stored_rules(), **({committed: stored_rules(committed)} if committed else {})}
    rules = update_rules(r["lessons"], committed)
    for b in rules:
        rules[b], notes = checked(rules[b], known, b, keep=old[b])
        r["checked"] += notes
        rules[b] = rules[b] or old[b]
    if how and how.lesson and not rulecheck.mentions([x for rs in rules.values() for x in rs], how.enemies):
        at = max(2, len(permanent.rules()))
        rules[None] = rules[None][:at] + [how.lesson] + rules[None][at:MAX_RULES - 1]
    began = next((x.get("t") for x in run if x.get("t")), None) or time.strftime("%Y-%m-%dT%H:%M:%S")
    fixed, notes = permanent.after_run(began, r["lessons"], old, rules, story)
    r["checked"] += notes
    write_lessons(r, won, floor, committed or "", asc)
    for b, kept in rules.items():
        write_rules(kept, b, fixed[b])
    say("review: lessons added to context/what_i_learned.md, rules kept: "
        + ", ".join(f"{len(kept)} {b or 'general'}" for b, kept in rules.items()) + f" [{time.time() - t:.0f}s]")
    for n in r["checked"]:
        say(f"  check: {n}")
    for l in r["lessons"]:
        say(f"  lesson: {l}")
    if tell:
        tell({"won": won, "build": committed, "summary": r.get("summary") or None, "mistakes": r["mistakes"],
              "what_worked": r["what_worked"], "lessons": r["lessons"], "corrections": r["checked"],
              "rules": [{"build": b, "rules": kept, "permanent": [x for x in kept if x in fixed[b]],
                         "added": [x for x in kept if x not in old[b]],
                         "dropped": [x for x in old[b] if x not in kept]} for b, kept in rules.items()]})
    return True


def main():
    if "--story" in sys.argv:
        print(run_story(last_run(load_records())))
        return
    from .run import Run
    st = Run.load()
    review_last_run([c.name for c in st.deck.cards], st.build)


if __name__ == "__main__":
    main()
