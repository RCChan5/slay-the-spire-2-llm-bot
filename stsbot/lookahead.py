"""Which of a few different turns is best for the whole fight, by playing each one on for the next turns.

planner.py scores one turn. Here its best turn is compared with other kinds of turn (more damage and less block, and
the best turn with another first card): each is played out several times with cards drawn at random from the rest of
the deck, the enemies' known order of moves (foresee.py; the average of their moves where it is not known), and the
planner playing the later turns. The turn that loses the least HP comes first.

    ranked(c, options, deck, states, names) -> the plans, best first, each with .ahead (what the next turns looked like)

Left out: relics, cards whose text is not understood, and most powers. It takes 0.1 to 0.4 s (LIMIT at most).
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, replace

from . import context as cx, giant
from .cards import KNOWN_TEXT, Effects, parse
from .foresee import _enter, _move, _states, is_attack
from .planner import Plan, plan_turn
from .screen import Card, Combat, Enemy

SAMPLES = 6  # how often each turn is played out
TURNS = 3  # how many turns on
WEIGHTS = (3.0, 1.2)  # what a lost HP weighs in the turns that go for damage (planner.HP_LOSS_WEIGHT is the usual one)
DEATH = 40  # a death counts as this many HP more than were left
FOE_HP = 0.15  # HP that each HP left on the enemies will still cost
LIMIT = 1.5  # seconds; the turns played out by then decide


@dataclass(frozen=True)
class CardRule:
    effects: Effects
    cost: int | None
    x_cost: bool = False
    exhausts: bool = False
    each_turn: int = 0  # Strength at the start of every turn (Demon Form)


def card_rule(name: str, saved: tuple[str, str] | None = None) -> CardRule | None:
    """A card's effects without Strength and the like. saved: (kind, text) from the tracked deck."""
    d, up = cx.card(name), name.endswith("+")
    if d is not None:
        kind, text = str(d.get("type", "")).title(), d.get("text_upgraded" if up else "text") or ""
        cost = d.get("cost_upgraded") if up and d.get("cost_upgraded") is not None else d.get("cost")
        words = d.get("keywords_upgraded" if up else "keywords") or []
    elif saved or name.rstrip("+") in KNOWN_TEXT:
        (kind, text), cost, words = saved or KNOWN_TEXT[name.rstrip("+")], 2 if name.startswith("Bash") else 1, []
    else:
        return None
    e = parse(" ".join(text.split()), kind)
    grows = re.search(r"start of your turn, gain (\d+) Strength", e.text)
    if grows:
        e.strength = 0
    is_x = str(cost).upper() == "X"
    return CardRule(e, cost if isinstance(cost, int) else None, is_x, e.exhaust or "Exhaust" in words,
                    int(grows.group(1)) if grows else 0)


class Foe:
    __slots__ = ("m", "hp", "max_hp", "block", "strength", "vuln", "weak", "state", "shown")

    def __init__(self, m: dict | None, hp: int, max_hp: int, state: str | None = None):
        self.m, self.hp, self.max_hp, self.state = m, hp, max_hp, state
        self.block = self.strength = self.vuln = self.weak = 0
        self.shown: tuple[int, int] | None = None  # this turn's attack as read on screen: (damage, hits)

    def copy(self) -> "Foe":
        n = Foe.__new__(Foe)
        for a in Foe.__slots__:
            setattr(n, a, getattr(self, a))
        return n


class Fight:
    """A fight that can be played on. rules: card name -> CardRule."""

    def __init__(self, rules: dict, foes: list[Foe], rng: random.Random, hp: int, max_hp: int, draw: list[str],
                 energy: int = 3):
        self.rules, self.foes, self.rng, self.hp, self.max_hp = rules, foes, rng, hp, max_hp
        self.draw, self.discard, self.hand = list(draw), [], []
        self.max_energy = self.energy = energy
        self.block = self.strength = self.dexterity = self.vuln = self.weak = self.frail = self.each_turn = 0
        self.keeps_block = False
        self.turn = 0

    def fork(self, rng: random.Random) -> "Fight":
        n = Fight.__new__(Fight)
        n.__dict__.update(self.__dict__)
        n.rng, n.foes = rng, [f.copy() for f in self.foes]
        n.hand, n.draw, n.discard = list(self.hand), list(self.draw), list(self.discard)
        return n

    @property
    def over(self) -> bool:
        return self.hp <= 0 or all(f.hp <= 0 for f in self.foes)

    def pull(self, k: int) -> None:
        for _ in range(k):
            if not self.draw:
                self.draw, self.discard = self.discard, []
                self.rng.shuffle(self.draw)
            if not self.draw or len(self.hand) >= 10:
                return
            self.hand.append(self.draw.pop())

    def start_turn(self) -> None:
        self.turn += 1
        self.energy = self.max_energy
        self.strength += self.each_turn
        if not self.keeps_block:
            self.block = 0
        self.pull(5)

    def _live(self, e: Effects) -> Effects:
        """The card as the game shows it now, with Strength, Weak, Dexterity and Frail counted."""
        if not (e.damage or e.block):
            return e
        damage = max(0, e.damage + self.strength) if e.damage else 0
        block = max(0, e.block + self.dexterity) if e.block else 0
        return replace(e, damage=int(damage * 0.75) if self.weak else damage,
                       block=int(block * 0.75) if self.frail else block)

    def attack(self, f: Foe) -> tuple[int, int]:
        if f.shown is not None:
            return f.shown
        more = (0.75 if f.weak else 1.0) * (1.5 if self.vuln else 1.0)
        if f.m is None:
            return 0, 1
        if f.state is None:  # its order is not known: the average of its moves
            sizes = [(x.get("damage") or 10) * (x.get("hits") or 1) if is_attack(x) else 0 for x in f.m.get("moves") or []]
            return max(0, int((sum(sizes) / len(sizes) + f.strength) * more)) if sizes else 0, 1
        x = _move(f.m, f.state)
        return (max(0, int(((x.get("damage") or 10) + f.strength) * more)), x.get("hits") or 1) if is_attack(x) else (0, 1)

    def view(self) -> Combat:
        """The fight as the bot reads it."""
        hand = []
        for n in self.hand:
            r = self.rules[n]
            hand.append(Card(n, r.cost, 0.0, 0.0, self._live(r.effects), r.x_cost))
        foes = []
        for f in self.foes:
            damage, hits = self.attack(f) if f.hp > 0 else (0, 1)
            foes.append(Enemy(max(0, f.hp), f.max_hp, 0.0, 0.0, damage, hits, block=f.block,
                              statuses={"Vulnerable": f.vuln} if f.vuln else {}))
        return Combat(self.hp, self.max_hp, self.block, self.energy, self.max_energy, self.turn, hand, foes)

    def play(self, i: int, target: int | None) -> bool:
        """One card. True if it drew cards."""
        name = self.hand.pop(i)
        r = self.rules[name]
        e = self._live(r.effects)
        hits = e.hits
        if r.x_cost:
            hits, self.energy = max(1, e.hits) * self.energy, 0
        else:
            self.energy -= r.cost or 0
        self.hp -= e.self_loss
        hit = [f for f in self.foes if f.hp > 0] if e.all_enemies else [self.foes[target]] if target is not None else []
        for f in hit:
            for _ in range(hits if e.damage else 0):
                d = int(e.damage * 1.5) if f.vuln else e.damage
                soak = min(f.block, d)
                f.block -= soak
                f.hp -= d - soak
            f.vuln += e.vulnerable
            f.weak += e.weak
        self.block += e.block
        self.strength += e.strength
        self.each_turn += r.each_turn
        self.energy += e.energy
        self.keeps_block |= name.startswith("Barricade")
        if name.startswith("Anger"):
            self.discard.append(name)
        if e.kind != "Power" and not r.exhausts:
            self.discard.append(name)
        self.pull(e.draw)
        return bool(e.draw)

    def end_turn(self) -> None:
        self.discard += self.hand
        self.hand = []
        attacks = [(f, *self.attack(f)) for f in self.foes if f.hp > 0]
        self.vuln, self.weak, self.frail = (max(0, n - 1) for n in (self.vuln, self.weak, self.frail))
        for f, _, _ in attacks:
            f.block = 0
        for f, damage, hits in attacks:
            for _ in range(hits if damage else 0):
                soak = min(self.block, damage)
                self.block -= soak
                self.hp -= damage - soak
            f.shown = None
            f.vuln, f.weak = max(0, f.vuln - 1), max(0, f.weak - 1)
            if f.m is not None and f.state is not None:
                self._effects(f, _move(f.m, f.state).get("effects") or [])
                after = _enter(f.m, _states(f.m).get(f.state, {}).get("next"), f.state)
                f.state = self.rng.choice(sorted(after)) if after else None
        if self.hp > 0:
            self.start_turn()

    def _effects(self, f: Foe, effects: list[dict]) -> None:
        for q in effects:
            n, power, on = q.get("amount") or 0, q.get("power"), q.get("target")
            if q.get("type") == "gain_block":
                f.block += n
            elif q.get("type") != "apply_power":
                continue
            elif on == "self" and power in ("Strength", "Ritual"):
                f.strength += n
            elif on == "player" and power in ("Weak", "Vulnerable", "Frail", "Strength", "Dexterity"):
                a = {"Vulnerable": "vuln"}.get(power, power.lower())
                setattr(self, a, getattr(self, a) + n)

    def follow(self, p: Plan) -> None:
        """Play a plan until something is drawn or dies; an empty plan ends the turn."""
        plays = [(self.hand[a.card], a.target) for a in p.actions]
        if not plays:
            self.end_turn()
        for name, t in plays:
            if t is not None and self.foes[t].hp <= 0:
                return
            if self.play(self.hand.index(name), t) or self.over:
                return


def choices(c: Combat, options: list[Plan]) -> list[Plan]:
    """The planner's best turn first, then different ones."""
    plans = list(options[:3])
    for w in WEIGHTS:
        plans.append(plan_turn(c, hp_weight=w))
    out = {}
    for p in plans:
        out.setdefault(tuple(sorted((c.hand[a.card].name, a.target or 0) for a in p.actions)), p)
    return list(out.values())


def play_on(start: Fight, first: Plan, rng: random.Random) -> tuple[float, bool]:
    """(what the turn costs over the next turns, whether the player died)"""
    f = start.fork(rng)
    f.rng.shuffle(f.draw)
    f.follow(first)
    steps = 0
    while not f.over and f.turn - start.turn < TURNS and steps < 30:
        f.follow(plan_turn(f.view()))
        steps += 1
    left = sum(max(0, x.hp) for x in f.foes)
    dead = f.hp <= 0
    # a death pays for the enemies too, or it would look cheaper than a turn survived against a big boss
    return start.hp - max(0, f.hp) + left * FOE_HP + (DEATH if dead else 0), dead


def from_screen(c: Combat, deck, states: list[set], names: list[str], rng: random.Random) -> Fight | None:
    """The fight as read. deck: the tracked cards (.name, .kind, .text). None if it cannot be played on."""
    rules = {}
    for d in deck:
        rules.setdefault(d.name, card_rule(d.name, (d.kind, d.text)))
    for h in c.hand:
        if rules.get(h.name) is None:
            if h.effects is None:
                return None
            rules[h.name] = CardRule(h.effects, h.cost, h.x_cost, h.effects.exhaust)
    rest = [d.name for d in deck if rules[d.name] is not None]
    for h in c.hand:
        if h.name in rest:
            rest.remove(h.name)
    foes = []
    for i, e in enumerate(c.enemies):
        name = names[i] if i < len(names) else ""
        opts = sorted(states[i]) if i < len(states) else []
        f = Foe(cx.monster(name) if name else None, e.hp, e.max_hp, rng.choice(opts) if opts else None)
        f.block, f.strength = e.block, e.statuses.get("Strength", 0)
        f.vuln, f.weak = e.statuses.get("Vulnerable", 0), e.statuses.get("Weak", 0)
        f.shown = (e.intent_damage if e.incoming else 0, e.intent_hits)
        foes.append(f)
    s = c.statuses
    f = Fight(rules, foes, rng, c.hp, c.max_hp, rest, c.max_energy)
    f.energy, f.block, f.turn = c.energy, c.block, c.turn
    f.strength, f.dexterity = s.get("Strength", 0), s.get("Dexterity", 0)
    f.vuln, f.weak, f.frail = s.get("Vulnerable", 0), s.get("Weak", 0), s.get("Frail", 0)
    f.each_turn = s.get("Demon Form", 0)
    f.keeps_block = "Barricade" in s
    f.hand = [h.name for h in c.hand]
    return f


def ranked(c: Combat, options: list[Plan], deck, states: list[set], names: list[str], seed: int = 0) -> list[Plan]:
    """The turns to choose from, the one that costs least over the next turns first. Unchanged when there is nothing to
    compare or the fight cannot be played on: an erupting Waterfall Giant takes no damage, which Fight does not know."""
    if any(giant.ERUPTING in e.statuses for e in c.enemies):
        return options
    plans = choices(c, options)
    if len(plans) < 2 or not any(e.hp > 0 for e in c.enemies):
        return options
    end = time.time() + LIMIT
    cost, deaths, n = [0.0] * len(plans), [0] * len(plans), 0
    for k in range(SAMPLES):
        if k and time.time() > end:
            break
        start = from_screen(c, deck, states, names, random.Random(seed * 1000 + k))
        if start is None:
            return options
        # the same draws for every plan, so that they differ by the plan and not by luck
        for i, p in enumerate(plans):
            x, dead = play_on(start, p, random.Random(seed * 1000 + k))
            cost[i] += x
            deaths[i] += dead
        n += 1
    order = sorted(range(len(plans)), key=lambda i: cost[i])
    out = []
    for i in order:
        p = plans[i]
        more = (cost[i] - cost[order[0]]) / n
        p.ahead = ("costs least over the next turns" if i == order[0] else f"about {more:.0f} HP worse over the next turns"
                   if more >= 1 else "about as good over the next turns") + (
                       f", died in {deaths[i]} of {n} tries" if deaths[i] else "")
        out.append(p)
    end_now = [p for p in options if not p.actions and all(p is not q for q in out)]
    return out + end_now
