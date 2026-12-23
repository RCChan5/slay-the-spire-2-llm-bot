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
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from stsbot import context as cx
from stsbot import lookahead as la
from stsbot.cards import effects_for, fill_from_known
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


def steps(paths: list[Path]) -> list[Step]:
    out: list[Step] = []
    relics, floor, names = [], 0, []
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
                                    names=names, relics=relics, floor=floor))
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


def ready(s: Step, played: list[str]) -> tuple[Combat, list[str]]:
    """The Combat with its cards' effects and what the bot knows of the fight. played: the turn's cards before it."""
    c = read_again(s.c)
    names = names_for(c, s.names)
    monsters = [cx.monster(n) if n else None for n in names]
    watch = TurnWatch()
    watch.turn = c.turn
    try:
        watch.traits(c, monsters)
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    for h in c.hand:
        d = cx.card(h.name) or {}
        kind = str(d.get("type", "")).title()
        h.effects = effects_for(h.name, s.texts.get(h.name, ""), kind)
        fill_from_known(h.effects, d.get("text_upgraded" if h.name.endswith("+") else "text") or "", kind)
        h.x_cost = str(d.get("cost")).upper() == "X"
    kinds = [str((cx.card(n) or {}).get("type", "")).title() for n in played]
    c.attacks, c.skills, c.played = kinds.count("Attack"), kinds.count("Skill"), len(played)
    c.relics = relic_rules(s.relics)
    return c, names


def read_again(c: Combat) -> Combat:
    return Combat(c.hp, c.max_hp, c.block, c.energy, c.max_energy, c.turn, [Card(h.name, h.cost, h.x, h.y) for h in c.hand],
                  [Enemy(e.hp, e.max_hp, e.x, e.y, e.intent_damage, e.intent_hits, block=e.block, statuses=dict(e.statuses),
                         intent_attack=e.intent_attack) for e in c.enemies], statuses=dict(c.statuses))


def simulate(first: Step, before: list[str], plays: list[tuple[str, int | None]], end: bool) -> list[tuple[int, int, int]] | None:
    """(HP the enemies have left, own HP, own block) after these cards, for some seeds; own HP after the enemies' turn if
    end. None: it cannot be simulated."""
    c, names = ready(first, before)
    deck = [SimpleNamespace(name=n, kind="", text="") for n in dict.fromkeys([h.name for h in c.hand] + [n for n, _ in plays])]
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
        foes, block = sum(max(0, x.hp) for x in f.foes), f.block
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

    def add(self, told: list[int], real: int, about: str, chance: bool, why: dict) -> int:
        err = min((x - real for x in told), key=abs) if chance else told[0] - real
        self.errors.append(err)
        self.real.append(real)
        if err:
            self.off.append({"error": err, "real": real, "about": about, **why})
        return err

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
    card = Tally("one card, damage")
    own = Tally("one card, own block")
    finish = Tally("enemies' turn, HP lost")
    then = Tally("same, as told at the time")
    turn_damage = Tally("whole turn, damage")
    turn_lost = Tally("whole turn, HP lost")
    by_card, by_foe = defaultdict(list), defaultdict(list)
    turns: dict[tuple, list[Step]] = {}
    fight, prev = 0, None
    kept: list[Step] = []
    for s in all_steps:  # a screen that was read twice before anything was done counts once
        if kept and not kept[-1].did and not kept[-1].spoiled and same_fight(kept[-1], s) and kept[-1].c.turn == s.c.turn:
            s.names = s.names or kept[-1].names
            kept.pop()
        kept.append(s)
    for s in kept:
        if prev is None or not same_fight(prev, s):
            fight += 1
        turns.setdefault((fight, s.c.turn), []).append(s)
        prev = s
    keys = list(turns)
    for k, key in enumerate(keys):
        ts = turns[key]
        after = turns.get((key[0], key[1] + 1))
        nxt = after[0] if after else None
        played, whole, chance = [], "", False
        damage_err = 0
        for i, s in enumerate(ts):
            b = ts[i + 1] if i + 1 < len(ts) else None
            if not s.did and not s.spoiled:
                whole = whole or "not known what was played"
                left["not known what was played"] += 1
                continue
            if s.spoiled:
                whole = whole or s.spoiled
                left[s.spoiled] += 1
                continue
            if s.did == "end turn":
                if nxt is None:
                    left["last turn of the fight"] += 1
                    whole = whole or "last turn of the fight"
                    continue
                try:
                    told = simulate(s, played, [], True)
                except Exception as x:  # a check of the simulator: count it, do not stop
                    left[f"error {type(x).__name__}"] += 1
                    continue
                if told is None:
                    left["a card that is not in the data"] += 1
                    continue
                lost = s.c.hp - nxt.c.hp
                names = "+".join(sorted(set(filter(None, names_for(s.c, s.names))))) or "?"
                err = finish.add([s.c.hp - x[1] for x in told], lost, names, len({x[1] for x in told}) > 1,
                                 {"t": s.t, "state": s.t and _short(s.c), "next": _short(nxt.c)})
                by_foe[names].append(err)
                if m := re.match(r"End turn \(.*?take (\d+) of", s.plan):
                    then.add([int(m.group(1))], lost, names, False, {"t": s.t, "state": _short(s.c), "next": _short(nxt.c)})
                continue
            if b is None:
                left["the fight ended with this card"] += 1
                whole = whole or "last turn of the fight"
                played.append(s.did)
                continue
            text = (s.texts.get(s.did) or (cx.card(s.did) or {}).get("text") or "").lower()
            chance |= "random" in text
            if changed(s.c, b.c):
                left["enemies came, or were read differently"] += 1
                whole = whole or "enemies came, or were read differently"
                played.append(s.did)
                continue
            try:
                told = simulate(s, played, [(s.did, s.target)], False)
            except Exception as x:
                told = None
                left[f"error {type(x).__name__}"] += 1
            if told is None:
                left["a card that is not in the data"] += 1
            else:
                now = foes_hp(s.c)
                why = {"t": s.t, "state": _short(s.c), "next": _short(b.c), "target": s.target}
                rnd = "random" in text
                err = card.add([now - x[0] for x in told], now - foes_hp(b.c), s.did, rnd, why)
                own.add([x[2] for x in told], b.c.block, s.did, rnd, why)
                if damage_err and err == -damage_err:
                    card.off[-1]["misread"] = True  # two screens in a row are off by the same, one up and one down
                    if len(card.off) > 1:
                        card.off[-2]["misread"] = True
                damage_err = err
                by_card[s.did].append(err)
            played.append(s.did)
        tops = [e.max_hp for e in ts[0].c.enemies]
        if len(set(tops)) < len(tops) and len(ts[-1].c.enemies) < len(tops):
            whole = whole or "one of several alike died: which one is not in the log"
        ends = ts[-1].did == "end turn"
        if whole or not ends or nxt is None or changed(ts[0].c, ts[-1].c):
            left["whole turns left out"] += 1
            continue
        plays = [(s.did, s.target) for s in ts[:-1]]
        try:
            told = simulate(ts[0], [], _aims(ts), True) if len(plays) == len(ts) - 1 else None
        except Exception as x:
            left[f"error {type(x).__name__} in a whole turn"] += 1
            told = None
        if told is None:
            left["whole turns left out"] += 1
            continue
        names = "+".join(sorted(set(filter(None, names_for(ts[0].c, ts[0].names))))) or "?"
        why = {"t": ts[0].t, "state": _short(ts[0].c), "next": _short(nxt.c), "cards": [p[0] for p in plays]}
        start = foes_hp(ts[0].c)
        turn_damage.add([start - x[0] for x in told], start - foes_hp(ts[-1].c), names, chance, why)
        turn_lost.add([ts[0].c.hp - x[1] for x in told], ts[0].c.hp - nxt.c.hp, names, chance or len({x[1] for x in told}) > 1, why)
    return {"tallies": [turn_damage, turn_lost, card, own, finish, then], "left": left, "by_card": by_card, "by_foe": by_foe,
            "fights": fight, "turns": len(turns)}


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
    misread = sum(bool(x.get("misread")) for x in got["tallies"][2].off)
    print(f"one card, damage: {len(got['tallies'][2].off)} misses, {misread} of them undone on the next screen (misread HP)")
    print("left out:", dict(got["left"]))
    print("cards most off:", worst(got["by_card"], 12))
    print("enemies most off:", worst(got["by_foe"], 12))
    for t in got["tallies"][:5]:
        for x in sorted(t.off, key=lambda x: -abs(x["error"]))[:a.examples]:
            print(f"\n[{t.what}] {x}")
    if a.out:
        a.out.write_text(json.dumps({t.what: t.off for t in got["tallies"]}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
