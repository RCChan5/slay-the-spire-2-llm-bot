"""How accurate is the simulator? Replays the turns of the real runs from the logs with the cards that were played, and
compares the damage dealt and the HP lost with what the next screen showed.

    python -m tools.simcheck logs/20261222.jsonl logs/20261223.jsonl [--since 2026-12-23T04:30] [--out data/simcheck.json]

Only reads the logs (and context/): it can run while the bot plays. What cannot be compared is counted and left out: turns
with a potion or a choice of cards, enemies that came or went, the last turn of a fight (no screen follows it).
"""

from __future__ import annotations

import argparse
import json
import random
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

from stsbot import context as cx
from stsbot import lookahead as la
from stsbot.cards import effects_for, fill_from_known, parse
from stsbot.planner import plan_turn
from stsbot.relicrules import rules as relic_rules
from stsbot.screen import Card, Combat, Enemy
from stsbot.turnwatch import TurnWatch

STATE = re.compile(r"turn (-?\d+)  HP (\d+)/(\d+) block (\d+)(.*?)  energy (\d+)/(\d+)  hand \[(.*)\]  enemies \[(.*)\]$")
FOE = re.compile(r"(-?\d+)/(\d+)(?: block (\d+))?(.*?) intent (\d+)(?:=(\d+)x(\d+))?( \(not an attack\))?$")
CARD = re.compile(r"(.+?)\((None|-?\d+)\)(?:, |$)")
CHOICE = re.compile(r"(.+?)(?: -> enemy (\d+))?$")
CHOOSES = ("fight_choice", "hand_prompt", "pile_pick", "many_select", "deck_select")
SEEDS = 5  # the simulator is asked this often, for what is left to chance


def statuses(text: str) -> dict[str, int]:
    out = {}
    for part in text.strip().split(","):
        name, _, n = part.strip().rpartition(" ")
        if name and re.fullmatch(r"-?\d+", n):
            out[name] = int(n)
        elif name and n in ("True", "False"):
            out[name] = int(n == "True")
    return out


def read(state: str) -> Combat | None:
    """The Combat that Combat.summary() was made from, as far as it tells."""
    m = STATE.match(state)
    if not m:
        return None
    turn, hp, most, block, st, energy, full, hand, foes = m.groups()
    enemies = []
    for i, part in enumerate(p for p in foes.split("; ") if p):
        f = FOE.match(part)
        if not f:
            return None
        n, top, wall, own, all_in, each, hits, calm = f.groups()
        enemies.append(Enemy(int(n), int(top), 0.55 + 0.1 * i, 0.7, int(each or all_in), int(hits or 1), block=int(wall or 0),
                             statuses=statuses(own), intent_attack=False if calm else True if int(all_in) else None))
    cards = [Card(n, None if cost == "None" else int(cost), 0.1 * i, 0.8) for i, (n, cost) in enumerate(CARD.findall(hand))]
    return Combat(int(hp), int(most), int(block), int(energy), int(full), int(turn), cards, enemies, statuses=statuses(st))


@dataclass
class Step:
    """One screen of a fight and what the bot did on it."""

    c: Combat
    t: str
    texts: dict
    plan: str = ""
    did: str = ""  # a card's name, "end turn", or "" if it is not known
    target: int | None = None
    spoiled: str = ""  # why what follows cannot be compared
    names: list = field(default_factory=list)
    relics: list = field(default_factory=list)
    floor: int = 0
    ascension: int = 0
    bare: bool = False  # the log has no statuses for this screen (turn_over)
    ready: tuple = (None, [])  # the Combat as the bot had it, and the names of the enemies


def steps(paths: list[Path]) -> list[Step]:
    out: list[Step] = []
    relics, floor, names, ascension = [], 0, [], 0
    for path in paths:
        for line in path.open(encoding="utf-8"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            kind = r.get("kind")
            last = out[-1] if out else None
            if kind in ("combat", "turn_over"):
                if kind == "combat" and not r.get("play", True):
                    continue
                floor = r.get("floor", floor)
                c = read(r["state"])
                if c is not None:
                    out.append(Step(c, r["t"], r.get("cards") or {}, r.get("plan", ""), "end turn" if kind == "turn_over" else "",
                                    names=names, relics=relics, floor=floor, ascension=ascension, bare=kind == "turn_over"))
            elif kind == "new_run" and last is None:
                ascension = int(r.get("ascension") or 0)
            elif kind == "relics":
                relics = r["relics"]
            elif last is None:
                continue
            elif kind == "llm_fight":
                m = CHOICE.match(r.get("choice") or "")
                names = last.names = r.get("enemies") or []
                if m:
                    last.did, last.target = m.group(1), int(m.group(2)) - 1 if m.group(2) else None
            elif kind == "potion":
                last.spoiled = "a potion was used"
            elif kind == "play_failed":
                last.spoiled = "the card did not play"
            elif kind in CHOOSES:
                last.spoiled = last.spoiled or "cards were chosen"
            elif kind in ("new_run", "game_over"):
                ascension = int(r.get("ascension", ascension) or 0)
                last.spoiled = "the run ended"
    return out


def names_for(c: Combat, names: list[str]) -> list[str]:
    """Which name belongs to which enemy: by its HP."""
    out, left = [], [n for n in names if n and cx.monster(n)]
    for e in c.enemies:
        def off(n):
            hp = cx.monster(n).get("hp") or {}
            lo, hi = hp.get("min") or 0, max(hp.get("asc_max") or 0, hp.get("max") or 0)
            return 0 if lo <= e.max_hp <= hi else min(abs(e.max_hp - lo), abs(e.max_hp - hi))
        n = min(left, key=off, default="")
        out.append(n if n and (off(n) <= 0.2 * e.max_hp or len(set(left)) == 1) else "")
    return out


def ready(s: Step, watch: TurnWatch) -> tuple[Combat, list[str]]:
    """The Combat as the bot had it: with its cards' effects and what it remembers of the fight."""
    c = read_again(s.c)
    names = names_for(c, s.names)
    monsters = [cx.monster(n) if n else None for n in names]
    watch.see(c)
    c.turn = s.c.turn
    watch.turn = c.turn
    c.double_in, c.double_every = watch.doubles_in(s.relics)
    watch.traits(c, monsters, s.ascension)
    watch.skittish(c, monsters)
    bases = []
    for h in c.hand:
        d = cx.card(h.name) or {}
        kind = str(d.get("type", "")).title()
        base = d.get("text_upgraded" if h.name.endswith("+") else "text") or ""
        h.effects = effects_for(h.name, s.texts.get(h.name, "") or base, kind)
        fill_from_known(h.effects, base, kind)
        h.x_cost = str(d.get("cost")).upper() == "X"
        bases.append(parse(base, kind).block)
    watch.mark(c, monsters, bases)
    c.relics = relic_rules(s.relics)
    c.attacks, c.skills, c.played, c.powers = watch.kinds["Attack"], watch.kinds["Skill"], watch.cards, watch.powers
    c.exhausted, c.rage, c.ashes, c.hurt = watch.exhausted, watch.rage, watch.ashes, watch.hurt
    c.sheltered, c.reflect = watch.sheltered, watch.reflect
    return c, names


def this_turn(c: Combat, name: str, target: int | None) -> int | None:
    """The damage of one card as the plan for this turn counts it, which goes by the numbers on the card. None: it depends
    on the rest of the hand, or it has no plan of its own."""
    h = next((h for h in c.hand if h.name == name), None)
    if h is None or h.effects is None or h.effects.exhausts_hand or h.effects.attack_energy:
        return None
    options: list = []
    now = replace(c.relics, seventh_all=0, shield_one=0, empty_all=0)  # these hit at the end of the turn
    plan_turn(replace(c, hand=[h], reflect=0, relics=now), options)
    # what comes at the end of the turn anyway (relics) is in both numbers
    idle = next((int(m.group(1)) for p in options if not p.actions and (m := re.match(r"deal (-?\d+)", p.why))), 0)
    for p in options:
        if len(p.actions) == 1 and p.actions[0].target == target and (m := re.match(r"deal (-?\d+)", p.why)):
            n = int(m.group(1)) - idle
            if ", kill 0," in p.why:
                return n
            return None if target is None else min(n, c.enemies[target].hp)  # more than the enemy had left does not show
    return None


def misread_hp(told: list[int], a: Combat, b: Combat, after: Combat | None) -> str:
    """Is a digit missing in the HP read, or was an enemy not read at all? told: the HP of each enemy as simulated."""
    alive = [(hp, e.max_hp) for hp, e in zip(told, a.enemies) if hp > 0]
    seen = [e.max_hp for e in b.enemies]
    for hp, top in alive:
        if top not in seen:
            return "an enemy was not read" if hp >= 10 or after is not None and top in [e.max_hp for e in after.enemies] else ""
        now = [e.hp for e in b.enemies if e.max_hp == top]
        for n in now:
            for x, y in ((str(n), str(hp)), (str(hp), str(n))):
                if len(x) < len(y) and abs(n - hp) >= 10 and (y.startswith(x) or y.endswith(x)):
                    return "a digit of the HP was not read"
    if after is not None and len(b.enemies) == len(after.enemies) == 1 and after.enemies[0].hp > b.enemies[0].hp + 5:
        return "the HP went up again"
    if any(x.hp > y.hp + 9 for x, y in zip(b.enemies, a.enemies) if x.max_hp == y.max_hp and len(b.enemies) == len(a.enemies)):
        return "the HP went up again"
    return ""


def unread_vulnerable(c: Combat, names: list[str], did: str, target: int | None, real: int) -> str:
    """Would the damage fit if the enemies hit were Vulnerable, or were not?"""
    was = [e.statuses.get("Vulnerable", 0) for e in c.enemies]
    try:
        for n in (0, 1):
            for e in c.enemies:
                e.statuses["Vulnerable"] = n
            told = play(c, names, [(did, target)], False)
            if [bool(x) for x in was] != [bool(n)] * len(was) and told and any(foes_hp(c) - sum(x[0]) == real for x in told):
                return "Vulnerable on an enemy was not read" if n else "Vulnerable was read and not there"
    finally:
        for e, n in zip(c.enemies, was):
            e.statuses["Vulnerable"] = n
    return ""


def another_intent(s: Step, c: Combat, names: list[str], plays: list, watch_lost: int) -> bool:
    """Would the HP lost fit if one enemy had made another of its moves than the one that was read?"""
    for i, n in enumerate(names):
        m = cx.monster(n) if n else None
        if not m:
            continue
        e = c.enemies[i]
        strong = e.statuses.get("Strength", 0)
        moves = {(0, 1)} | {((x.get(k) or 0) + strong, x.get("hits") or 1) for x in m.get("moves") or []
                            for k in ("damage", "damage_asc") if x.get(k)}
        for d, hits in moves:
            if (d, hits) == (e.intent_damage, e.intent_hits):
                continue
            for part in ({1.0, 0.75} if e.statuses.get("Weak") else {1.0}):
                more = 1.5 if c.statuses.get("Vulnerable") else 1.0
                was = e.intent_damage, e.intent_hits, e.intent_attack
                e.intent_damage, e.intent_hits, e.intent_attack = int(d * part * more), hits, None
                told = play(c, names, plays, True)
                e.intent_damage, e.intent_hits, e.intent_attack = was
                if told and any(s.c.hp - x[1] == watch_lost for x in told):
                    return True
    return False


def read_again(c: Combat) -> Combat:
    return Combat(c.hp, c.max_hp, c.block, c.energy, c.max_energy, c.turn, [Card(h.name, h.cost, h.x, h.y) for h in c.hand],
                  [Enemy(e.hp, e.max_hp, e.x, e.y, e.intent_damage, e.intent_hits, block=e.block, statuses=dict(e.statuses),
                         intent_attack=e.intent_attack) for e in c.enemies], statuses=dict(c.statuses))


def play(c: Combat, names: list[str], plays: list[tuple[str, int | None]], end: bool) -> list[tuple[list[int], int, int]] | None:
    """(the HP of each enemy, own HP, own block) after these cards, for some seeds; own HP after the enemies' turn if end.
    None: it cannot be simulated."""
    added = {h.name for h in c.hand if h.effects and h.effects.kind == "Status"}  # not in the deck: their texts count
    deck = [SimpleNamespace(name=n, kind="", text="") for n in dict.fromkeys([h.name for h in c.hand] + [n for n, _ in plays])
            if n not in added]
    if any(la.card_rule(d.name) is None for d in deck):
        return None
    out = []
    for seed in range(SEEDS):
        f = la.from_screen(c, deck, [set()] * len(c.enemies), names, random.Random(seed))
        if f is None:
            return None
        f.draw = []
        for name, target in plays:
            at = next((i for i, n in enumerate(f.hand) if n.rstrip(la.BOUND) == name), None)
            if at is None:  # drawn on the way
                f.hand.append(name)
                at = len(f.hand) - 1
            if target is not None and target >= len(f.foes):
                return None
            f.play(at, target)
        foes, block = [max(0, x.hp) for x in f.foes], f.block
        if end:
            f.end_turn()
        out.append((foes, max(0, f.hp), block))
    return out


def foes_hp(c: Combat) -> int:
    return sum(max(0, e.hp) for e in c.enemies)


def changed(a: Combat, b: Combat) -> bool:
    """An enemy is there that was not there before."""
    return bool(Counter(e.max_hp for e in b.enemies) - Counter(e.max_hp for e in a.enemies))


def same_fight(a: Step, b: Step) -> bool:
    return a.floor == b.floor and a.c.turn <= b.c.turn <= a.c.turn + 1 and a.c.max_hp > 0


class Tally:
    def __init__(self, what: str):
        self.what, self.errors, self.real, self.off = what, [], [], []
        self.causes: Counter = Counter()

    def add(self, told: list[int], real: int, about: str, chance: bool, why: dict, cause=None) -> int:
        err = min((x - real for x in told), key=abs) if chance else told[0] - real
        self.errors.append(err)
        self.real.append(real)
        if err:
            why = {**why, "cause": (cause() if cause else "") or "open"}
            self.causes[why["cause"]] += 1
            self.off.append({"error": err, "real": real, "about": about, **why})
        return err

    def late(self) -> None:
        """The last two cards are off by the same, one up and one down: the screen between them still showed the old HP."""
        a, b = self.errors[-2:] if len(self.errors) > 1 else (0, 0)
        if abs(a) >= 5 and a * b < 0 and abs(a + b) <= 2 and len(self.off) > 1:
            for x in self.off[-2:]:
                self.causes[x["cause"]] -= 1
                x["cause"] = "the screen was read before the HP had changed"
                self.causes[x["cause"]] += 1

    def line(self) -> str:
        n = len(self.errors)
        if not n:
            return f"{self.what}: nothing to compare"
        size = sorted(abs(e) for e in self.errors)
        near = [sum(s <= k for s in size) / n for k in (0, 1, 3, 5)]
        return (f"{self.what}: n={n} exact {near[0]:.1%} within1 {near[1]:.1%} within3 {near[2]:.1%} within5 {near[3]:.1%} "
                f"meanabs {sum(size) / n:.2f} p90 {size[int(0.9 * (n - 1))]} bias {sum(self.errors) / n:+.2f} real avg {sum(self.real) / n:.1f}")


def run(all_steps: list[Step]) -> dict:
    left = Counter()
    card, now = Tally("one card, damage, turns ahead"), Tally("one card, damage, this turn's plan")
    own = Tally("one card, own block, turns ahead")
    finish, then = Tally("enemies' turn, HP lost"), Tally("same, as told at the time")
    turn_damage, turn_lost = Tally("whole turn, damage, turns ahead"), Tally("whole turn, HP lost, turns ahead")
    by_card, by_now, by_foe = defaultdict(list), defaultdict(list), defaultdict(list)
    kept: list[Step] = []
    for s in all_steps:  # a screen that was read twice before anything was done counts once
        if kept and not kept[-1].did and not kept[-1].spoiled and same_fight(kept[-1], s) and kept[-1].c.turn == s.c.turn:
            s.names = s.names or kept[-1].names
            kept.pop()
        kept.append(s)
    fight, turns, watch, prev = 0, {}, TurnWatch(), None
    ready_at = []  # what the bot knew at each step
    for s in kept:
        if prev is None or not same_fight(prev, s):
            fight, watch = fight + 1, TurnWatch()
        elif prev.did == "end turn" or prev.c.turn != s.c.turn:
            watch.end_turn(prev.c)
        try:
            c, names = ready(s, watch)
        except Exception as x:  # a check of the simulator: count it, do not stop
            left[f"error {type(x).__name__} reading"] += 1
            c, names = None, []
        s.ready = c, names
        turns.setdefault((fight, s.c.turn), []).append(s)
        if c is not None and s.did not in ("", "end turn"):
            at = next((i for i, h in enumerate(c.hand) if h.name == s.did), None)
            if at is not None:
                watch.played(c, at)
                watch.aimed(c, s.target if s.target is not None and s.target < len(c.enemies) else None, c.hand[at].effects)
        prev = s

    def told_by(*args):
        try:
            return play(*args)
        except Exception as x:
            left[f"error {type(x).__name__}"] += 1
            return None

    for key, ts in turns.items():
        after = turns.get((key[0], key[1] + 1))
        nxt = after[0] if after else None
        whole, chance, bad = "", False, ""
        for i, s in enumerate(ts):
            b = ts[i + 1] if i + 1 < len(ts) else None
            c, names = s.ready
            problem = s.spoiled or ("" if s.did else "not known what was played") or ("" if c is not None else "not read")
            if not problem and s.did == "end turn" and nxt is None or not problem and s.did != "end turn" and b is None:
                problem = "the fight ended"
            if not problem and b is not None and s.did != "end turn" and changed(s.c, b.c):
                problem = "enemies came, or were read differently"
            if problem:
                left[problem] += 1
                whole = whole or problem
                continue
            if s.did == "end turn":
                plays, at = [], s
                if s.bare:  # from the screen before, with the last card
                    at = ts[i - 1] if i else s
                    if not i or at.spoiled or at.did in ("", "end turn") or at.ready[0] is None:
                        left["the turn ended by itself and nothing before it was read"] += 1
                        continue
                    c, names, plays = *at.ready, [(at.did, at.target)]
                told = told_by(c, names, plays, True)
                if told is None:
                    left["not simulated"] += 1
                    continue
                lost = at.c.hp - nxt.c.hp
                who = "+".join(sorted(set(filter(None, names)))) or "?"
                why = {"t": s.t, "state": _short(at.c), "played": plays, "next": _short(nxt.c)}
                err = finish.add([at.c.hp - x[1] for x in told], lost, who, len({x[1] for x in told}) > 1, why,
                                 lambda: "another move than the one read fits" if another_intent(at, c, names, plays, lost) else "")
                by_foe[who].append(err)
                if s.bare and s.c.turn == at.c.turn:
                    c, names = s.ready
                bad = bad or (finish.off[-1]["cause"] if err else "")
                if m := re.match(r"End turn \(.*?take (\d+) of", s.plan):
                    then.add([int(m.group(1))], lost, who, False, why)
                continue
            text = (s.texts.get(s.did) or (cx.card(s.did) or {}).get("text") or "").lower()
            rnd = "random" in text
            chance |= rnd
            start, real = foes_hp(s.c), foes_hp(s.c) - foes_hp(b.c)
            why = {"t": s.t, "text": text[:90], "state": _short(s.c), "next": _short(b.c), "target": s.target}
            later = ts[i + 2].c if i + 2 < len(ts) else nxt.c if nxt else None
            told = told_by(c, names, [(s.did, s.target)], False)
            if told is None:
                left["not simulated"] += 1
                continue
            hp = min((x[0] for x in told), key=lambda x: abs(start - sum(x) - real))
            err = card.add([start - sum(x[0]) for x in told], real, s.did, rnd, why, lambda: misread_hp(hp, s.c, b.c, later)
                           or unread_vulnerable(c, names, s.did, s.target, real))
            by_card[s.did].append(err)
            if i and ts[i - 1].did not in ("", "end turn"):
                card.late()
            if err and card.off[-1]["cause"] != "open":
                bad = bad or card.off[-1]["cause"]
            own.add([x[2] for x in told], b.c.block, s.did, rnd, why)
            try:
                n = this_turn(c, s.did, s.target)
            except Exception as x:
                left[f"error {type(x).__name__} in this turn's plan"] += 1
                n = None
            if n is not None and not rnd:
                err = now.add([n], real, s.did, False, why, lambda: misread_hp(
                    hp if start - sum(hp) == n else [e.hp - (n if j == (s.target or 0) else 0) for j, e in enumerate(s.c.enemies)],
                    s.c, b.c, later) or unread_vulnerable(c, names, s.did, s.target, real))
                by_now[s.did].append(err)
                if i and ts[i - 1].did not in ("", "end turn"):
                    now.late()
        tops = [e.max_hp for e in ts[0].c.enemies]
        if len(set(tops)) < len(tops) and len(ts[-1].c.enemies) < len(tops):
            whole = whole or "one of several alike died: which one is not in the log"
        if whole or ts[-1].did != "end turn" or nxt is None or changed(ts[0].c, ts[-1].c):
            left["whole turns left out"] += 1
            continue
        c, names = ts[0].ready
        told = told_by(c, names, _aims(ts), True)
        if told is None:
            left["whole turns left out"] += 1
            continue
        who = "+".join(sorted(set(filter(None, names)))) or "?"
        why = {"t": ts[0].t, "state": _short(ts[0].c), "next": _short(nxt.c), "cards": [s.did for s in ts[:-1]]}
        start = foes_hp(ts[0].c)
        turn_damage.add([start - sum(x[0]) for x in told], start - foes_hp(ts[-1].c), who, chance, why, lambda: bad)
        turn_lost.add([ts[0].c.hp - x[1] for x in told], ts[0].c.hp - nxt.c.hp, who, chance or len({x[1] for x in told}) > 1, why,
                      lambda: bad)
    return {"tallies": [now, finish, then, turn_damage, turn_lost, card, own], "left": left, "by_card": by_card, "by_now": by_now,
            "by_foe": by_foe, "fights": fight, "turns": len(turns)}


def _aims(ts: list[Step]) -> list[tuple[str, int | None]]:
    """The cards of a turn with their targets as places in the first screen: enemies that died since are gone from later ones."""
    out, first = [], [e.max_hp for e in ts[0].c.enemies]
    for s in ts[:-1]:
        t = s.target
        if t is not None and t < len(s.c.enemies) and len(s.c.enemies) < len(first):
            now, at, spot = [e.max_hp for e in s.c.enemies], 0, 0
            for j, top in enumerate(now):
                at = next((k for k in range(at, len(first)) if first[k] == top), spot)
                spot = at
                if j == t:
                    break
                at += 1
            t = spot
        out.append((s.did, t))
    return out


def _short(c: Combat) -> str:
    foes = "; ".join(f"{e.hp}/{e.max_hp} b{e.block} {e.statuses or ''} i{e.intent_damage}x{e.intent_hits}" for e in c.enemies)
    return f"T{c.turn} hp{c.hp} b{c.block} e{c.energy} {c.statuses or ''} [{','.join(h.name for h in c.hand)}] | {foes}"


def worst(groups: dict, n: int) -> str:
    rows = [(sum(abs(e) for e in v), k, v) for k, v in groups.items() if any(v)]
    return "; ".join(f"{k} {sum(map(bool, v))}/{len(v)} off, sum {total}, usual {Counter(e for e in v if e).most_common(1)[0][0]:+d}"
                     for total, k, v in sorted(rows, key=lambda r: -r[0])[:n])


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("logs", nargs="+", type=Path)
    p.add_argument("--since", default="", help="only lines from this time on (2026-12-23T04:30)")
    p.add_argument("--until", default="~")
    p.add_argument("--out", type=Path, default=None, help="write every miss to this file")
    p.add_argument("--examples", type=int, default=0, help="print so many of the biggest misses of each kind")
    a = p.parse_args()
    if not cx.available():
        raise SystemExit("context/ is missing: without the card and monster files nothing can be compared")
    got = run([s for s in steps(a.logs) if a.since <= s.t <= a.until])
    print(f"{got['fights']} fights, {got['turns']} turns")
    for t in got["tallies"]:
        print(t.line())
        if t.causes:
            n = len(t.errors)
            fair = n - sum(k for c, k in t.causes.items() if c != "open")
            print(f"    misses: {dict(t.causes)}; exact where the screen was read right: {(fair - t.causes['open']) / max(1, fair):.1%}")
    print("left out:", dict(got["left"]))
    print("cards most off, this turn's plan:", worst(got["by_now"], 12))
    print("cards most off, turns ahead:", worst(got["by_card"], 12))
    print("enemies most off:", worst(got["by_foe"], 12))
    for t in got["tallies"][:2]:
        for x in sorted((x for x in t.off if x["cause"] == "open"), key=lambda x: -abs(x["error"]))[:a.examples]:
            print(f"\n[{t.what}] {x}")
    if a.out:
        a.out.write_text(json.dumps({t.what: t.off for t in got["tallies"]}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
