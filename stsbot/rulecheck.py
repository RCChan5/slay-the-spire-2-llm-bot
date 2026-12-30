"""Checks what the LLM learned from a run against facts, before it is kept (review.py uses this after every run).

    python -m stsbot.rulecheck    # check the rules that are stored now; changes nothing

Four kinds of mistakes can be proven without asking the LLM, and are:
- an event option said to cost HP that does not (or another amount): from the options in the logs,
- a card called an attack, skill, Power, block card or AoE card that it is not: from the card data,
- a build told to skip one of its own key cards, or a card called a core card of a build that does not list it:
  from the build guides.
Also from the log: how the bot died (death), as the LLM once missed that a boss at 0 HP exploded.
- a fight said to have cost less HP than it did: from the fights of the run in the log,
- damage on the first turns against an enemy that is asleep then (the review wrote that after runs 9 and 14).
Everything else (is the advice any good?) is not checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import context as cx

STATE = re.compile(r"turn (\d+)\s+HP (\d+)/(\d+) block (\d+).*?energy (\d+)/(\d+)")
ENEMIES = re.compile(r"enemies \[(.*)\]")
ENEMY_HP = re.compile(r"(\d+)/(\d+)")
TAKE = re.compile(r"take (\d+) of (\d+)")

HP_LOSS = re.compile(r"\b(?:lose|pay|take)\s+(\d+)\s+(?:max\s+)?(?:HP|damage)", re.I)
# "-14 HP", "costs 14 HP", "for 14 HP", "lose HP", "HP-costing"
HP_CLAIM = re.compile(r"[-\u2212](\d+)\s*HP|\b(?:los(?:e|es|ing)|cost(?:s|ing)?|pay(?:s|ing)?|for)\s+(?:you\s+)?(?:(\d+)\s+)?HP"
                      r"|\bHP-cost(?:ing)?|\bHP cost", re.I)
NO_COST = re.compile(r"\b(?:no|without|free|zero|0)\b", re.I)

KIND = r"(block cards?|aoe cards?|attacks?|skills?|powers?)"
KIND_LIST = re.compile(KIND + r"\b([^().;:]{0,40})\(([^)]*)\)", re.I)
KIND_LIKE = re.compile(KIND + r"\s+(?:like|such as)\s+([^().;:]*)", re.I)
IS_KIND = r"\s+(?:is|was)\s+an?\s+(?:[\w-]+\s+){0,3}?" + KIND + r"\b"
SKIP = re.compile(r"\b(?:skip|avoid|cut|remove|don['\u2019]t take|never take|do not take)\b", re.I)
CONDITION = re.compile(r"\b(?:until|before|unless|without|only|if|when|once|while|after|extra|more|second)\b", re.I)


@dataclass
class Facts:
    """What the logs say about event options: name -> [(event title, text)]."""
    options: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    # the fights of the run that a review is about: (floor, enemy names, HP lost as review.hp_losses gives it)
    fights: list[tuple[int | None, list[str], list[int]]] = field(default_factory=list)


def real_options(event: dict) -> list[tuple[str, str]]:
    """The (name, text) options of a logged event; [] when a card on the screen was read as an event."""
    out = []
    for o in event.get("options") or []:
        name, _, text = str(o).partition(": ")
        if not name or name.endswith(".") or re.search(r"\d", name):
            return []
        out.append((name.strip(), text.strip()))
    return out


def facts(records: list[dict]) -> Facts:
    f = Facts()
    for r in records:
        if r.get("kind") == "event":
            for name, text in real_options(r):
                seen = f.options.setdefault(name, [])
                if text and (r.get("title", ""), text) not in seen:
                    seen.append((r.get("title", ""), text))
    return f


# ---------- one statement
def _event_problems(text: str, f: Facts) -> list[str]:
    out = []
    for part in re.split(r"[,;:.()]|\band\b|\bor\b|\bbut\b|\bthen\b", text):
        m = HP_CLAIM.search(part)
        if not m or NO_COST.search(part):
            continue
        said = m.group(1) or m.group(2)
        for name, known in f.options.items():
            if not known or not re.search(r"\b" + re.escape(name) + r"\b", part):
                continue
            costs = [HP_LOSS.search(t) for _, t in known]
            if any(c and (said is None or c.group(1) == said) for c in costs):
                continue
            title, what = known[-1]
            other = next((f"{n} is the option that does: {t}" for n, ks in f.options.items() for ti, t in ks
                          if ti == title and n != name and HP_LOSS.search(t)), "")
            out.append(f"the event option {name} ({title}) " + ("costs another amount of HP" if any(costs) else "costs no HP")
                       + f"; its text is: {what}" + (f" {other}" if other else ""))
    return out


def _is_kind(card: dict, kind: str) -> bool:
    text = card.get("text") or ""
    kind = kind.lower().rstrip("s")
    if kind == "block card":
        return bool(re.search(r"\bBlock\b", text))
    if kind == "aoe card":
        return bool(re.search(r"\bALL\b", text))
    return str(card.get("type", "")).lower() == kind


def _kind_problems(text: str) -> list[str]:
    claims = []
    for m in KIND_LIST.finditer(text):
        kind = (re.findall(KIND + r"\b", m.group(2), re.I) or [m.group(1)])[-1]  # the word nearest the brackets
        claims.append((kind, m.group(3)))
    claims += [(m.group(1), m.group(2)) for m in KIND_LIKE.finditer(text)]
    found = [(kind, name) for kind, names in claims for name in sorted(cx.cards_named(names))]
    found += [(m.group(1), name) for name in sorted(cx.cards_named(text))
              for m in [re.search(re.escape(name) + r"\+?" + IS_KIND, text, re.I)] if m]
    out = []
    for kind, name in dict.fromkeys(found):
        c = cx.card(name)
        if c and not _is_kind(c, kind):
            out.append(f"{name} is not one of the {kind.lower().rstrip('s')}s: it is a {c.get('type')} with the text: "
                       + " ".join((c.get("text") or "").split()))
    return out


def _guide_problems(text: str, build: str | None) -> list[str]:
    out = []
    if build and cx.find_build(build):
        key = cx.build_cards(build, "Key cards")
        for part in re.split(r"[;:.]", text):
            m = SKIP.search(part)
            if not m or CONDITION.search(part) or re.search(r"\b(?:never|not|don['\u2019]t)\s+$", part[:m.start()], re.I):
                continue
            for name in sorted(cx.cards_named(part[m.end():]) & key):
                out.append(f"{name} is a key card in the player's {cx.find_build(build)} guide, so it is not one to skip")
    for name in sorted(cx.cards_named(text)):
        m = re.search(re.escape(name) + r"\+?(?:[^.;:]{0,25},?\s+which)?,?\s+is\s+(?:a\s+)?(?:core|key)(?:\s+card)?\s+(?:for|to|of|in)\s+(?:the\s+)?([\w /-]+)",
                      text)
        b = next((b for b in cx.build_names() if m and re.match(re.escape(b) + r"\b", m.group(1), re.I)), None)
        if b and name not in cx.build_cards(b, "Key cards") | cx.build_cards(b, "Good cards"):
            out.append(f"the player's {b} guide does not list {name} as a card for that build")
    return out


SLEEPERS = re.compile(r"\bMatriarch\b", re.I)
AT_ONCE = re.compile(r"front-?\s?load|\bturns?\s+(?:1|one)\b|\bfirst\s+(?:\w+\s+)?turns?\b|\bright away\b|\bimmediately\b|\brace\b", re.I)


def _sleep_problems(text: str) -> list[str]:
    for part in re.split(r"[;.]", text):
        if SLEEPERS.search(part) and AT_ONCE.search(part) and not re.search(r"\b(?:a?sleep\w*|wak\w+)\b", part, re.I):
            return ["Lagavulin Matriarch is asleep on the first turns, and losing HP wakes it early: leave it asleep for Powers and "
                    "card draw, and put the damage on its last sleeping turn and right after it wakes"]
    return []


COST = re.compile(r"\bcost(?:s|ing)?\s+(?:(?:it|you|the bot)\s+)?(?:(?:only|just|about)\s+)?(\d+)\b(?!\s*(?:energy|gold|cards?|max)|[-\u2013/])", re.I)
FLOOR = re.compile(r"\bfloors?[ -](\d+)", re.I)
HP_NEAR = 3  # numbers this close count as the same


def _loss_problems(text: str, f: Facts) -> list[str]:
    out, start = [], 0
    for m in COST.finditer(text):
        part, start = text[start:m.start()], m.end()
        if re.search(r"\bturns?\b", part + text[m.end():m.end() + 15], re.I):
            continue  # one turn's loss, not the fight's
        said, floors = int(m.group(1)), {int(x) for x in FLOOR.findall(part)}
        for name in dict.fromkeys(n for _, names, _ in f.fights for n in names if n.lower() in part.lower()):
            of = [(fl, lost) for fl, names, lost in f.fights if name in names and lost]
            of = [x for x in of if x[0] in floors] or of
            if of and all(lost[0] > said + HP_NEAR and not any(abs(x - said) <= HP_NEAR for x in lost) for _, lost in of):
                out.append(f"the fight against {name}" + (f" on floor {of[-1][0]}" if of[-1][0] else "")
                           + f" cost {of[-1][1][0]} HP, not {said}")
    return out


def problems(text: str, f: Facts, build: str | None = None) -> list[str]:
    """What is provably wrong in this statement; [] if nothing is."""
    return _event_problems(text, f) + _kind_problems(text) + _guide_problems(text, build) + _sleep_problems(text) + _loss_problems(text, f)


# ---------- how the bot died
@dataclass
class Death:
    text: str  # the facts, for the story
    enemies: list[str]
    lesson: str = ""  # set when an enemy without HP left killed the bot: this must reach the rules


def fight_names(names: list[str], state: str) -> list[str]:
    """The fight's enemy names without repeats of one enemy that was read twice."""
    m = ENEMIES.search(state)
    n = len([e for e in m.group(1).split(";") if ENEMY_HP.search(e)]) if m else 0
    return list(dict.fromkeys(names)) if n and len(names) > n else names


def death(states: list[tuple[str, str]], names: list[str], floor=None) -> Death | None:
    """states: (state, plan) of the last fight's decisions, in order; the bot was dead after the last one."""
    read = [(STATE.search(s), ENEMIES.search(s), p) for s, p in states]
    read = [(m, e.group(1), p) for m, e, p in read if m and e]
    if not read:
        return None
    m, alive, plan = read[-1]
    turn, hp, _, block, energy, _ = map(int, m.groups())
    names = list(dict.fromkeys(names))
    who = ", ".join(names) or "the enemies"
    head = f"How it died (certain, from the log{f', floor {floor}' if floor else ''}): the enemy turn after turn {turn} took the last {hp} HP"
    end = f" The bot had {block} block and " + (f"{energy} energy unspent." if energy else "had spent all its energy.")
    seen = [e for _, e, _ in read if ENEMY_HP.search(e)]
    empty = 0
    for _, e, _ in reversed(read):
        if ENEMY_HP.search(e):
            break
        empty += 1
    low = seen and all(int(a) <= int(b) // 4 for a, b in ENEMY_HP.findall(seen[-1]))
    if "Erupting" in alive or (empty >= 2 and low):
        data = [t for n in names for t in (cx.monster(n) or {}).get("special_mechanics") or [] if "co-op" not in t]
        return Death(f"{head}. {who} had already fallen to 0 HP and still dealt that damage afterwards."
                     + (f" Game data: {'; '.join(data)}." if data else "") + end, names,
                     f"{who} still hits after falling to 0 HP (it took the last {hp} HP once): keep HP and Block for the "
                     "turns after that.")
    t = TAKE.search(plan)
    if t and int(t.group(1)) < hp:
        return Death(f"{head}, but the screen showed only {t.group(2)} incoming damage: the attack was read wrong or came "
                     f"from something the bot did not see. Enemies: {who}.{end}", names)
    return Death(f"{head}. {t.group(2) if t else 'Too much'} damage was incoming from {who}.{end}", names)


def mentions(texts: list[str], names: list[str]) -> bool:
    return any(n.lower() in t.lower() for t in texts for n in names)


def main():
    from . import review
    f = facts(review.load_records(days=1000))
    bad = 0
    for b in [None] + cx.build_names():
        for r in review.stored_rules(b):
            for p in problems(r, f, b):
                bad += 1
                print(f"{b or 'Any deck'}: {r}\n  WRONG: {p}")
    print(f"{bad} problem(s) found; {len(f.options)} event options known from the logs")


if __name__ == "__main__":
    main()
