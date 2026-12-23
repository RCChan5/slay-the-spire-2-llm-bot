"""Which of a few different turns is best for the whole fight, by playing each one on for the next turns.

planner.py scores one turn. Here its best turn is compared with other kinds of turn (more damage and less block, and
the best turn with another first card): each is played out several times with cards drawn at random from the rest of
the deck, the enemies' known order of moves (foresee.py; the average of their moves where it is not known), and the
planner playing the later turns. The turn that loses the least HP comes first.

    ranked(c, options, deck, states, names) -> the plans, best first, each with .ahead (what the next turns looked like)

The Waterfall Giant's explosion after its fall is played too, and the Powers in POWERS. The relics
in relicrules.py act too. Left out: other relics, cards whose
text is not understood, and all other powers. It takes 0.1 to 0.4 s (LIMIT at most).
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass, replace

from . import context as cx, giant
from .cards import KNOWN_TEXT, Effects, parse
from .foresee import WAKES_WITH, _enter, _move, _order, _states, comes_back, is_attack
from .planner import HP_LOSS_WEIGHT, Plan, plan_turn
from .relicrules import NONE, Gain, after_card, at_end
from .screen import Card, Combat, Enemy
from .turnwatch import BACK_IN, starts_with

SAMPLES = 6  # how often each turn is played out
TURNS = 3  # how many turns on
WEIGHTS = (3.0, 1.2)  # what a lost HP weighs in the turns that go for damage (planner.HP_LOSS_WEIGHT is the usual one)
POWER_WEIGHT = 5.0  # what a Power weighs in the turn that plays one while it can
REVIVE_WEIGHT = 40.0  # what a kill that comes back costs in the turns that wear all parts down
BLOCK_TURN = 12  # the block a usual turn gives, against the Waterfall Giant's explosion
DEATH = 40  # a death counts as this many HP more than were left
# HP that each HP left on the enemies will still cost. With 0.15 the bot blocked itself to death against bosses that get
# stronger: 35% won against Lagavulin Matriarch, 50% with this. No difference in normal fights (26 kinds of fight tested).
FOE_HP = 0.45
DAZED = "Dazed"
LIMIT = 1.5  # seconds; the turns played out by then decide


@dataclass(frozen=True)
class CardRule:
    effects: Effects
    cost: int | None
    x_cost: bool = False
    exhausts: bool = False
    powers: tuple = ()  # what a Power does later in the fight: (name of a POWERS entry, amount)


# Powers that act on later turns, by their text (group 1: the amount) and by the status they show as on screen
POWERS = {"strength": (r"start of your turn, gain (\d+) Strength", "Demon Form"),
          "energy": (r"Gain (\d+) Energy at the start of each turn", "Pyre"),
          "mantle": (r"start of your turn, lose 1 HP and gain (\d+) Block", "Crimson Mantle"),
          "plating": (r"Gain (\d+) Plating", "Plating"),
          "double": (r"first time you gain Block from a card each turn, (double)", "Unmovable"),
          "ash": (r"Whenever a card is Exhausted, gain (\d+) Block", "Feel No Pain"),
          "jugger": (r"Whenever you gain Block, deal (\d+) damage", "Juggernaut")}


# Cards that exhaust themselves. The card file leaves the word out; these showed it on screen (runs 1 to 15). For others
# it is known once the text on screen was read.
EXHAUSTS = {"Slimed", "Feed", "Tremble", "Panic Button", "Infernal Blade", "Offering", "Molten Fist", "Fiend Fire",
            "Thinking Ahead", "Impervious", "Dominate", "Forgotten Ritual", "Not Yet", "Master of Strategy", "Shockwave",
            "Dark Shackles", "Production", "Discovery", "Prolong", "Alchemize"}

# What monsters put on the player for the rest of the fight
CURSES = ("Mind Rot", "Sloth", "Disintegration", "No Block", "Smoggy")


def powers_of(text: str) -> tuple:
    found = ((k, re.search(rx, text, re.I)) for k, (rx, _) in POWERS.items())
    return tuple((k, int(m.group(1)) if m.group(1).isdigit() else 1) for k, m in found if m)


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
    text = " ".join(text.split())
    if saved and (replay := re.search(r"(?:^|\.\s*)(Replay\s*\d*)\s*(?:\.|$)", saved[1])) and "Replay" not in text:
        text += f" {replay.group(1)}."  # an enchantment: only this copy has it, not the card's own data
    e = parse(text, kind)
    is_x = str(cost).upper() == "X"
    return CardRule(e, cost if isinstance(cost, int) else None, is_x, e.exhaust or "exhaust" in words or name.rstrip("+") in EXHAUSTS
                    or bool(saved and re.search(r"\bExhaust\.", saved[1])),
                    powers_of(e.text) if e.kind == "Power" else ())


class Foe:
    __slots__ = ("m", "hp", "max_hp", "block", "strength", "vuln", "weak", "state", "shown", "steam", "fuse", "ghost",
                 "thorns", "spark", "asleep", "hive", "dazed", "plating",
                 "skittish", "calm", "back", "gone")

    def __init__(self, m: dict | None, hp: int, max_hp: int, state: str | None = None):
        self.m, self.hp, self.max_hp, self.state = m, hp, max_hp, state
        self.block = self.strength = self.vuln = self.weak = 0
        self.steam = 0  # Steam Eruption: it explodes for this a turn after it falls (giant.py)
        self.ghost = 0  # Intangible: turns in which every hit on it deals 1
        self.thorns = 0  # damage to the player for every hit of an Attack
        self.spark = 0  # Vital Spark: what a Skill adds to every enemy hit this turn
        self.asleep = 0  # Asleep: turns until it wakes by itself; losing HP wakes it at once
        self.hive = 0  # Personal Hive (Entomancer): Dazed that each hit of an Attack puts into the draw pile
        self.dazed = False  # woken this turn: it does nothing until the next one
        self.plating = 0  # block at the end of its turn, one less each time
        self.skittish = 0  # block it gains after the first card that hits it in a turn
        self.calm = 0  # as much of it as is still to come this turn
        self.back = comes_back(m)  # Reattach: the HP it comes back with after it was killed
        self.gone = 0  # killed: the enemy turns until then
        self.fuse = 0  # fallen: the player's turns until it explodes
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
        self.block = self.strength = self.dexterity = self.vuln = self.weak = self.frail = 0
        self.powers: dict[str, int] = {}  # POWERS in play
        self.doubled = False  # a card has given block this turn: Unmovable has done its work
        self.keeps_block = False
        self.attacks = 0  # Attacks played this turn (Stomp gets cheaper with each)
        self.tender = False  # each card lowers Strength and Dexterity by 1 until the end of the turn
        self.tendered = 0  # by how much they are lower now
        self.double_in: int | None = None  # as in screen.Combat
        self.double_every = 0
        self.relics = NONE
        self.skills = self.played = 0  # this turn, as attacks
        self.spent = False  # a card was exhausted this turn
        self.rage = 0  # Rage: block for each Attack this turn
        self.power_cards = 0  # Powers played this fight
        self.flower = 0  # Happy Flower: turns since its last energy
        self.puzzle = True  # Centennial Puzzle has not acted yet
        self.clay = 0  # Self-Forming Clay: block for the next turn
        self.next_energy = self.next_draw = 0  # what this turn earned for the next one
        self.taint = 0  # Tainted since the intents were read
        self.curses: dict[str, int] = {}  # CURSES the player has
        self.turn = 0

    def fork(self, rng: random.Random) -> "Fight":
        n = Fight.__new__(Fight)
        n.__dict__.update(self.__dict__)
        n.rng, n.foes, n.powers = rng, [f.copy() for f in self.foes], dict(self.powers)
        n.hand, n.draw, n.discard = list(self.hand), list(self.draw), list(self.discard)
        return n

    @property
    def over(self) -> bool:
        return self.hp <= 0 or all(f.hp <= 0 and not f.fuse for f in self.foes)

    def pull(self, k: int) -> None:
        for _ in range(k):
            if not self.draw:
                self.draw, self.discard = self.discard, []
                self.rng.shuffle(self.draw)
                if self.draw:
                    self.gain_block(self.relics.shuffle_block)
            if not self.draw or len(self.hand) >= 10:
                return
            self.hand.append(self.draw.pop())

    def start_turn(self) -> None:
        self.turn += 1
        r, t = self.relics, self.turn
        self.energy = self.max_energy + self.powers.get("energy", 0) + self.next_energy + (self.energy if r.keeps_energy and t > 1 else 0)
        self.strength += self.powers.get("strength", 0)
        self.doubled = False
        self.attacks = self.skills = self.played = self.rage = 0
        self.spent = False
        self.strength += self.tendered
        self.dexterity += self.tendered
        self.tendered = 0
        if self.double_in:
            self.double_in -= 1
        if not self.keeps_block:
            self.block = min(self.block, r.keeps_block)
        if self.powers.get("mantle"):
            self.hp -= 1
            self.gain_block(self.powers["mantle"])
        cards = 5 + self.next_draw - self.curses.get("Mind Rot", 0)
        self.next_energy = self.next_draw = 0
        if r is not NONE:
            cards += r.each_draw + (r.early_draw if t <= 3 else 0) + (r.fourth_draw if t % 4 == 0 else 0)
            self.energy += sum(n for k, n in r.turn_energy if k == t) + (r.late_energy if t >= 3 else 0)
            if r.third_energy:
                self.flower += 1
                if self.flower >= r.third_energy:
                    self.flower, self.energy = 0, self.energy + 1
            self.strength += r.each_strength + sum(n for k, n in r.turn_strength if k == t)
            self.dexterity += sum(n for k, n in r.turn_strength if k == t)
            self.gain_block(self.clay + r.each_block + sum(n for k, n in r.turn_block if k == t))
            self.clay = 0
            for f in self.foes:
                f.strength += r.each_foe_strength
            self.relic_hits(Gain(all=r.each_all + r.each_turn_all * t))
        self.pull(cards)

    def gain_block(self, n: int, card: bool = False) -> None:
        if card and n:
            twice = self.powers.get("double") and not self.doubled
            self.doubled = True
            n = 2 * n if twice else n
            if self.double_in == 0:
                n, self.double_in = 2 * n, self.double_every or None
        self.block += n
        foes = [f for f in self.foes if f.hp > 0]
        if n and foes and self.powers.get("jugger"):
            self.hurt(self.rng.choice(foes), self.powers["jugger"])

    def hurt(self, f: Foe, d: int) -> None:
        d = min(d, 1) if f.ghost else d
        soak = min(f.block, d)
        f.block -= soak
        f.hp -= d - soak
        if f.asleep and d > soak:
            f.asleep, f.dazed, f.plating = 0, True, 0  # waking takes its Plating away
        if f.hp <= 0 and f.steam and not f.fuse:
            f.fuse = 2  # it does nothing this turn and explodes at the end of the next one
        if f.hp <= 0 and f.back and not f.gone:
            f.gone = BACK_IN

    def relic_hits(self, g: Gain) -> None:
        for f in self.foes:
            if g.all and f.hp > 0:
                self.hurt(f, g.all)
        for d in g.one:
            alive = [f for f in self.foes if f.hp > 0]
            if alive:
                self.hurt(self.rng.choice(alive), d)

    def daze(self, n: int) -> None:
        self.rules = {**self.rules, DAZED: CardRule(Effects(kind="Status", unplayable=True, known=True), None)}
        for _ in range(n):
            self.draw.insert(self.rng.randrange(len(self.draw) + 1), DAZED)

    def lost(self, n: int) -> None:
        """The player lost HP."""
        self.hp -= n
        if n > 0:
            self.clay = self.relics.hurt_block
            if self.puzzle and self.relics.hurt_draw:
                self.puzzle = False
                self.next_draw += self.relics.hurt_draw  # drawn while the enemies act: in hand next turn

    def _live(self, e: Effects, name: str = "") -> Effects:
        """The card as the game shows it now, with Strength, Weak, Dexterity and Frail counted."""
        if not (e.damage or e.block):
            return e
        more = (self.relics.strike_damage if "Strike" in name else 0) + (
            self.relics.upgraded_damage if name.endswith("+") and e.kind == "Attack" else 0)
        damage = max(0, e.damage + self.strength + more) if e.damage else 0
        block = max(0, e.block + self.dexterity) if e.block else 0
        more = max(0, e.spent_block + self.dexterity) if e.spent_block else 0
        return replace(e, damage=int(damage * 0.75) if self.weak else damage,
                       block=int(block * 0.75) if self.frail else block,
                       spent_block=int(more * 0.75) if self.frail else more)

    def attack(self, f: Foe) -> tuple[int, int]:
        damage, hits = self._attack(f)
        return damage + self.taint if damage else 0, hits

    def _attack(self, f: Foe) -> tuple[int, int]:
        if f.asleep or f.dazed:
            return 0, 1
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

    def cost(self, r: CardRule) -> int | None:
        return r.cost if r.cost is None else max(0, r.cost - r.effects.cheaper * self.attacks)

    def view(self) -> Combat:
        """The fight as the bot reads it."""
        hand = []
        for n in self.hand:
            r = self.rules[n]
            hand.append(Card(n, self.cost(r), 0.0, 0.0, self._live(r.effects, n), r.x_cost))
        foes = []
        for f in self.foes:
            damage, hits = self.attack(f) if f.hp > 0 else (0, 1)
            if f.fuse:  # as giant.Eruption.stand_in shows it
                now = f.steam if f.fuse == 1 else 0
                foes.append(Enemy(giant.STAND_IN_HP, giant.STAND_IN_HP, 0.0, 0.0, now, 1, statuses={giant.ERUPTING: now}))
                continue
            foes.append(Enemy(max(0, f.hp), f.max_hp, 0.0, 0.0, damage, hits, block=f.block,
                              statuses={k: n for k, n in (("Vulnerable", f.vuln), ("Intangible", f.ghost),
                                                        ("Thorns", f.thorns), ("Vital Spark", f.spark), ("Asleep", f.asleep),
                                                        ("Personal Hive", f.hive), ("Skittish", f.calm), ("Reattach", f.back)) if n}))
        return Combat(self.hp, self.max_hp, self.block, self.energy, self.max_energy, self.turn, hand, foes,
                      statuses=dict(self.curses), tender=self.tender, double_in=self.double_in,
                      unmovable=bool(self.powers.get("double")), guarded=self.doubled,
                      double_every=self.double_every, relics=self.relics, attacks=self.attacks, skills=self.skills,
                      played=self.played, powers=self.power_cards, exhausted=self.spent, rage=self.rage)

    def play(self, i: int, target: int | None) -> bool:
        """One card. True if it drew cards."""
        name = self.hand.pop(i)
        r = self.rules[name]
        e = self._live(r.effects, name)
        hits, cost = e.hits, self.cost(r) or 0
        if r.x_cost:
            hits, self.energy = max(1, e.hits) * self.energy, 0
        else:
            self.energy -= cost
        gone = [n for n in self.hand if e.exhausts_hand == "all" or self.rules[n].effects.kind != "Attack"] if e.exhausts_hand else []
        for n in gone:
            self.hand.remove(n)
        times = len(gone) if e.per_exhausted else 1
        hits = hits * times if e.damage else hits
        gives = e.energy + (e.spent_energy if self.spent else 0) + e.attack_energy * sum(
            self.rules[n].effects.kind == "Attack" for n in self.hand)
        shield = e.block * times + (e.spent_block if self.spent else 0)
        self.spent |= bool(gone) or r.exhausts
        attacks, skills = self.attacks, self.skills  # before this card
        self.attacks += e.plays * (e.kind == "Attack")
        self.skills += e.plays * (e.kind == "Skill")
        self.power_cards += e.kind == "Power"
        self.played += 1
        self.hp -= e.self_loss
        hit = [f for f in self.foes if f.hp > 0] if e.all_enemies else [self.foes[target]] if target is not None else []
        for f in hit * e.plays:
            twice = 2 if e.twice_vulnerable and f.vuln else 1
            for _ in range(hits * twice if e.damage else 0):
                if f.hp > 0:
                    d = int(e.damage * (1.5 + self.relics.vulnerable)) if f.vuln else e.damage
                    self.hurt(f, max(d, f.block + self.relics.boot) if d > f.block else d)
                    if f.hive and e.kind == "Attack":
                        self.daze(f.hive)
                    if f.thorns and e.kind != "Potion":
                        soak = min(self.block, f.thorns)
                        self.block -= soak
                        self.lost(f.thorns - soak)
            if e.damage:  # Skittish: once the whole card has hit
                f.block, f.calm = f.block + f.calm, 0
            f.vuln += e.vulnerable
            f.weak += e.weak
        for _ in range(e.plays):
            self.gain_block(0 if self.curses.get("No Block") else shield, card=True)
            if e.kind == "Skill":
                self.taint += sum(f.spark for f in self.foes if f.hp > 0)
            if e.kind == "Attack":
                self.gain_block(self.rage)
        self.rage += e.rage
        self.strength += e.strength
        for k, n in r.powers:
            self.powers[k] = self.powers.get(k, 0) + n
        self.energy += gives
        self.keeps_block |= name.startswith("Barricade")
        if name.startswith("Anger"):
            self.discard.append(name)
        if e.kind != "Power" and not r.exhausts:
            self.discard.append(name)
        elif r.exhausts and self.powers.get("ash"):
            self.gain_block(self.powers["ash"])
        if gone and self.powers.get("ash"):
            self.gain_block(self.powers["ash"] * len(gone))
        if self.tender:
            self.strength, self.dexterity, self.tendered = self.strength - 1, self.dexterity - 1, self.tendered + 1
        more = 0  # cards drawn by relics
        for n in range(1, e.plays + 1):
            g = after_card(self.relics, e.kind, hits if r.x_cost else cost, len(gone) + r.exhausts if n == 1 else 0,
                           attacks + n, skills + n, self.power_cards)
            if g:
                self.gain_block(g.block)
                self.strength += g.strength
                self.dexterity += g.dexterity
                self.relic_hits(g)
                more += g.draw
        draw = 0 if self.relics.no_draw else e.draw * times + more
        self.pull(draw)
        return bool(draw)

    def end_turn(self) -> None:
        r, before = self.relics, self.hp
        g = at_end(r, self.block, len(self.hand), self.attacks, self.turn)
        if g:
            self.gain_block(g.block)
            self.relic_hits(g)
            self.next_energy = (r.calm_energy if not self.attacks else 0) + (r.spare_energy if self.energy > 0 else 0)
            self.next_draw += r.few_draw if self.played <= 3 else 0
        self.hand = [n for n in self.hand if n != DAZED]  # Ethereal
        if not r.keeps_hand:
            self.discard += self.hand
            self.hand = []
        share = 0.5 if r.few_cards_half and self.played <= 2 else 1
        attacks = [(f, int(d * share), h) for f in self.foes if f.hp > 0 for d, h in [self.attack(f)]]
        self.vuln, self.weak, self.frail = (max(0, n - 1) for n in (self.vuln, self.weak, self.frail))
        if self.powers.get("plating"):
            self.gain_block(self.powers["plating"])
            self.powers["plating"] -= 1
        self.taint = 0
        if burn := self.curses.get("Disintegration", 0):
            soak = min(self.block, burn)
            self.block -= soak
            self.lost(burn - soak)
        for f in self.foes:
            f.fuse -= f.fuse > 0
            if f.steam and f.hp <= 0 and not f.fuse:  # it explodes now
                self.hp -= max(0, f.steam - self.block)
                self.block, f.steam = max(0, self.block - f.steam), 0
        for f, _, _ in attacks:
            f.block = 0
        for f in self.foes:
            f.calm = f.skittish
        for f, damage, hits in attacks:
            for _ in range(hits if damage else 0):
                soak = min(self.block, damage)
                self.block -= soak
                hit = damage - soak
                self.lost(min(hit, max(0, r.most_loss - (before - self.hp))) if r.most_loss else hit)
            f.shown = None
            if f.plating:  # seen: 8, 8, 7, 6 on turns 1 to 4, each with as much block
                f.plating -= self.turn >= 2
                f.block += f.plating
            quiet, slept = f.asleep or f.dazed, f.asleep
            f.dazed, f.asleep = False, max(0, f.asleep - 1)
            if slept and not f.asleep:
                f.plating = 0  # waking takes it away; this turn's block stays (Slumbering Beetle)
            f.vuln, f.weak, f.ghost = max(0, f.vuln - 1), max(0, f.weak - 1), max(0, f.ghost - 1)
            if f.m is not None and f.state is not None and not quiet:
                self._effects(f, _move(f.m, f.state).get("effects") or [])
                after = _enter(f.m, _states(f.m).get(f.state, {}).get("next"), f.state)
                f.state = self.rng.choice(sorted(after)) if after else None
        for f in self.foes:
            f.gone -= f.gone > 0
            if f.back and f.hp <= 0 and not f.gone and not self.over:
                f.hp, f.block, f.strength, f.vuln, f.weak = f.back, 0, 0, 0, 0
                f.state = self.rng.choice(sorted(_enter(f.m, _order(f.m).get("initial"))) or [None])
        if self.hp > 0:
            self.start_turn()

    def _effects(self, f: Foe, effects: list[dict]) -> None:
        for q in effects:
            n, power, on = q.get("amount") or 0, q.get("power"), q.get("target")
            if q.get("type") == "gain_block":
                f.block += n
            elif q.get("type") != "apply_power":
                continue
            elif on == "self" and power == giant.POWER:
                f.steam += n
            elif on == "self" and power == "Intangible":
                f.ghost = max(1, n - 1)  # the turn it is gained in counts, and it covers the player's next one
            elif on == "self" and power == "Personal Hive":
                f.hive += n
            elif on == "self" and power == "Thorns":
                f.thorns = max(0, f.thorns + n)
            elif on == "player" and power == "Tender":
                self.tender = True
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
            if t is not None and self.foes[t].hp <= 0 and not self.foes[t].fuse:
                return
            if self.play(self.hand.index(name), t) or self.over:
                return


def choices(c: Combat, options: list[Plan]) -> list[Plan]:
    """The planner's best turn first, then different ones."""
    plans = list(options[:3])
    for w in WEIGHTS:
        plans.append(plan_turn(c, hp_weight=w))
    if any(h.effects and h.effects.kind == "Power" for h in c.hand):
        plans.append(plan_turn(c, power_weight=POWER_WEIGHT))
    if any(e.statuses.get("Reattach") for e in c.enemies):
        plans += [plan_turn(c, hp_weight=w, revive_cost=REVIVE_WEIGHT) for w in (HP_LOSS_WEIGHT, *WEIGHTS)]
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
    left = 0 if f.over and f.hp > 0 else sum(max(0, x.hp) or x.back for x in f.foes)
    owed = max((x.steam for x in f.foes), default=0) - BLOCK_TURN
    dead = f.hp <= 0 or (f.turn > start.turn and f.hp <= owed)  # the explosion still to come would kill
    # a death pays for the enemies too, or it would look cheaper than a turn survived against a big boss
    return start.hp - max(0, f.hp) + left * FOE_HP + (DEATH if dead else 0), dead


def from_screen(c: Combat, deck, states: list[set], names: list[str], rng: random.Random) -> Fight | None:
    """The fight as read. deck: the tracked cards (.name, .kind, .text). None if it cannot be played on."""
    rules = {}
    for d in deck:
        rules.setdefault(d.name, card_rule(d.name, (d.kind, d.text)))
    for h in c.hand:
        if rules.get(h.name) is not None and h.effects is not None and h.effects.replay != rules[h.name].effects.replay:
            rules[h.name] = card_rule(h.name, (h.effects.kind, h.effects.text)) or rules[h.name]
        if rules.get(h.name) is None:
            if h.effects is None:
                return None
            rules[h.name] = CardRule(h.effects, h.cost, h.x_cost, h.effects.exhaust)
        if h.effects is not None and h.effects.exhaust and not rules[h.name].exhausts:
            rules[h.name] = replace(rules[h.name], exhausts=True)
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
        f.ghost = e.statuses.get("Intangible", 0)
        f.thorns, f.spark = e.statuses.get("Thorns", 0), e.statuses.get("Vital Spark", 0)
        f.hive = e.statuses.get("Personal Hive", 0)
        f.calm = e.statuses.get("Skittish", 0)
        f.skittish = starts_with(f.m, "Skittish") or f.calm
        f.asleep, f.plating = e.statuses.get("Asleep", 0), e.statuses.get("Plating", 0)
        if f.asleep:
            f.state = WAKES_WITH.get((f.m or {}).get("id"))  # what it does once awake (None: the average of its moves)
        f.steam = e.statuses.get(giant.POWER, 0) or (giant.Eruption.expected(c.turn) if name == giant.NAME else 0)
        f.shown = (e.intent_damage if e.incoming else 0, e.intent_hits)
        foes.append(f)
    part = next((f for f in foes if f.back), None)
    for n in c.down if part else ():  # not on the screen, but they come back
        f = Foe(part.m, 0, part.max_hp)
        f.gone = n
        foes.append(f)
    s = c.statuses
    f = Fight(rules, foes, rng, c.hp, c.max_hp, rest, c.max_energy)
    f.energy, f.block, f.turn = c.energy, c.block, c.turn
    f.strength, f.dexterity = s.get("Strength", 0), s.get("Dexterity", 0)
    f.tender, f.tendered = c.tender, s.get("Tender", 0)
    f.double_in, f.double_every = c.double_in, c.double_every
    f.vuln, f.weak, f.frail = s.get("Vulnerable", 0), s.get("Weak", 0), s.get("Frail", 0)
    f.powers = {k: s[shown] or 1 for k, (_, shown) in POWERS.items() if shown in s}
    if c.unmovable:
        f.powers["double"] = 1
    f.doubled = c.guarded
    f.keeps_block = "Barricade" in s
    f.curses = {k: s[k] for k in CURSES if s.get(k)}
    f.hand = [h.name for h in c.hand]
    f.relics, f.skills, f.played, f.power_cards = c.relics, c.skills, c.played, c.powers
    f.spent, f.rage = c.exhausted, c.rage
    f.flower = rng.randrange(max(1, c.relics.third_energy))  # its count is not read
    f.puzzle = c.turn <= 2  # most likely it has acted by then
    f.attacks = max([c.attacks] + [(r.cost - h.cost) // r.effects.cheaper for h in c.hand
                           if (r := rules[h.name]).effects.cheaper and r.cost is not None and h.cost is not None])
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
