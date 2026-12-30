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

import math
import random
import re
import time
from dataclasses import dataclass, replace

from . import context as cx, giant
from .cards import KNOWN_TEXT, Effects, parse
from .foresee import STUN, WAKES_WITH, _enter, _move, _order, _states, comes_back, is_attack
from .newer import life
from .lasting import BURNING, POWERS, TURN, exhausts_picked, in_play, powers_of
from .planner import BEHIND, CRAB_RAGE, WITHER_EVERY, WITHER_STEP, HP_LOSS_WEIGHT, Plan, plan_turn
from .relicrules import NONE, Gain, after_card, at_end
from .screen import Card, Combat, Enemy
from .turnwatch import BACK_IN, GAS, KEEPS_HAND, STOCK_HP, starts_with

# How often each turn is played out. On the 30 hard fights of tools/ideasbench.py the first plan was 3.8 HP worse than the
# best one with 6, 1.1 with 12, 0.9 with 24 and 48; 24 take about half a second.
SAMPLES = 24
TURNS = 3  # how many turns on
WEIGHTS = (3.0, 1.2)  # what a lost HP weighs in the turns that go for damage (planner.HP_LOSS_WEIGHT is the usual one)
POWER_WEIGHT = 5.0  # what a Power weighs in the turn that plays one while it can
REVIVE_WEIGHT = 40.0  # what a kill that comes back costs in the turns that wear all parts down
BLOCK_TURN = 12  # the block a usual turn gives, against the Waterfall Giant's explosion
DEATH = 40  # a death counts as this many HP more than were left
# HP that each HP left on the enemies will still cost. With 0.15 the bot blocked itself to death against bosses that get
# stronger: 35% won against Lagavulin Matriarch, 50% with this. No difference in normal fights (26 kinds of fight tested).
FOE_HP = 0.45
PACE = 14  # the damage a usual turn does without Strength; each point of Strength adds HITS to it
HITS = 2
KEPT = 0.7  # HP that a point of block kept by Barricade saves later
PLAYED = 0.7  # the share of the cards in hand that gets played
FREE_SKILLS = 1.25  # Corruption: the energy that Skills no longer need goes into Attacks
SHIELD = 0.4  # HP saved by a point of block on a Skill that Corruption makes free (it can be played only once more)
EXPOSED = 0.4  # how much of the damage falls on Vulnerable enemies, for Cruelty
DRAWN = 3  # the damage that a card more in hand does
POWER_LEFT = 0.05  # by how much a Power whose later effect is not known shortens the rest of the fight
# The user's rule (run 16): early in a long fight a Power comes first once the block is enough. So many HP it may look worse.
POWER_FIRST = 6
LONG_FIGHT = 80  # HP left on the enemies
DAZED = "Dazed"
SURPRISE = ("Sneaky Gremlin", "Fat Gremlin")  # they come out of a Gremlin Merc
FLEES = "FLEE_MOVE"
BOUND = "~"  # ends the name of a Bound card in hand
BURN_BRIGHT, ENRAGED = "BURN_BRIGHT_FOR_ME_MOVE", "ENRAGE_MOVE"  # the Queen while her Amalgam lives, and once it is dead
ESCAPE = "Frantic Escape"
AMALGAM = 1.0  # what an HP of the Queen's Amalgam counts beside one of hers
SLIP_HP = 8  # the HP that one more Slippery is worth to the enemy: about what the hit it swallows would have done
ESCAPES = 3  # The Insatiable shuffles so many into the draw pile and as many into the discard pile (wiki; the file has 1)
BROOD = "Wriggler"  # what comes out of an Infested enemy
BROOD_HP = 19  # if the monster file does not say
DIZZY = "DIZZY_MOVE"  # the stunned turn of a Tunneler without block and of a Bowlbug whose attack was blocked
BLOAT = "BLOAT_MOVE"  # Living Fog brings a Gas Bomb (turnwatch.py)
EXPLODES = "EXPLODE_MOVE"  # a Gas Bomb is gone with its attack
BOOT_UP = "BOOT_UP_MOVE"  # what an Axebot does that takes the place of a dead one
ROBBED = 6  # the HP that a card counts which a Thieving Hopper gets away with
MAX_HP = 0.6  # the HP that a point of Max HP counts (Paper Cuts)
LIMIT = 1.5  # seconds; the turns played out by then decide


@dataclass(frozen=True)
class CardRule:
    effects: Effects
    cost: int | None
    x_cost: bool = False
    exhausts: bool = False
    powers: tuple = ()  # what a Power does later in the fight: (name of a POWERS entry, amount)


# Cards that exhaust themselves. The card file leaves the word out; these showed it on screen (runs 1 to 15). For others
# it is known once the text on screen was read.
EXHAUSTS = {"Slimed", "Feed", "Tremble", "Panic Button", "Infernal Blade", "Offering", "Molten Fist", "Fiend Fire",
            "Thinking Ahead", "Impervious", "Dominate", "Forgotten Ritual", "Not Yet", "Master of Strategy", "Shockwave",
            "Dark Shackles", "Production", "Discovery", "Prolong", "Alchemize"}

# What monsters put on the player for the rest of the fight
CURSES = ("Mind Rot", "Sloth", "Disintegration", "No Block", "Smoggy", "Constrict")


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
                 "skittish", "calm", "back", "gone", "slippery", "cap", "shell", "shell_left", "stun", "minion", "crab",
                 "slow", "brood", "plow", "flank", "sapped", "artifact", "enrage", "lives",
                 "stabs", "nemesis", "used", "curl", "flutter", "soar", "burrowed", "unreal", "ravenous", "galvanic", "rampart",
                 "grow", "suck", "cuts", "stole", "possess", "stock", "leaves", "binds", "imbalanced", "comes")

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
        self.slippery = 0  # so many more losses of HP are only 1
        self.cap = 0  # Hard to Kill: no hit takes more HP than this
        self.shell = 0  # Hardened Shell: the HP it can lose in a turn (0: any)
        self.shell_left = 0  # and still this turn
        self.stun = 0  # Plow, Shriek: at this HP it is stunned, once
        self.minion = starts_with(m, "Minion") > 0  # it leaves when no enemy but minions is left
        self.crab = starts_with(m, "Crab Rage") > 0  # it gains Strength and block when the other one dies
        self.slow = starts_with(m, "Slow") > 0  # each card played this turn makes later attacks hit it 10% harder
        self.brood = starts_with(m, "Infested")  # so many new enemies come out when it dies
        self.plow = False  # the stun takes its Strength away too (Ceremonial Beast)
        self.flank = starts_with(m, "Back Attack") > 0  # hits harder while the player looks the other way
        self.artifact = starts_with(m, "Artifact")  # so many more debuffs do nothing
        self.lives = 0  # Adaptable: so many times more it comes back, stronger
        self.enrage = 0  # Strength it gains for each Skill played
        self.stabs = False  # Painful Stabs: each hit that costs HP puts a Wound into the discard pile
        self.nemesis = False  # Intangible every other turn
        if m and m.get("lives"):
            self.begin_life()
        self.curl = starts_with(m, "Curl Up")  # block it gains once, after the first card that hurts it
        self.flutter = 0  # Attacks deal half damage to it until they have hit it so often: that stuns it
        self.soar = False  # Attacks deal half damage to it until its next attack
        self.burrowed = False  # its block stays; it is stunned once that is gone
        self.unreal = starts_with(m, "Illusion") > 0  # killed, it is back next turn with all its HP
        self.minion |= self.unreal
        self.ravenous = starts_with(m, "Ravenous")  # another one dies: it is stunned and gains so much Strength
        self.galvanic = starts_with(m, "Galvanic")  # damage to the player for each Power played
        self.rampart = starts_with(m, "Rampart")  # block it gives the Turret Operator before each of the player's turns
        self.grow = starts_with(m, "Territorial") + starts_with(m, "High Voltage")  # Strength at the end of its turn
        self.suck = starts_with(m, "Suck")  # Strength for each hit that costs the player HP
        self.cuts = starts_with(m, "Paper Cuts")  # Max HP that each such hit costs
        self.possess = "strength" if starts_with(m, "Possess Strength") else "dexterity" if starts_with(m, "Possess Speed") else ""
        self.stole = 0  # what it took of that: the player gets it back when it dies
        self.stock = starts_with(m, "Stock")  # so many more take its place
        self.leaves = starts_with(m, "Escape Artist")  # its turns until it is gone
        self.binds = any(q.get("power") == "Constrict" for x in (m or {}).get("moves") or [] for q in x.get("effects") or [])
        self.imbalanced = starts_with(m, "Imbalanced") > 0  # its attack fully blocked: stunned next turn
        self.comes = SURPRISE if starts_with(m, "Surprise") else ()  # who appears when it dies
        self.used = 0  # how often it has made the move that grows
        self.sapped = 0  # Strength it has lost until the end of the turn
        self.fuse = 0  # fallen: the player's turns until it explodes
        self.shown: tuple[int, int] | None = None  # this turn's attack as read on screen: (damage, hits)

    def begin_life(self) -> None:
        """The powers of the life it is in."""
        self.lives = life(self.m, self.max_hp)[0]
        self.enrage = starts_with(self.m, "Enrage") if self.lives == 2 else 0
        self.stabs, self.nemesis = self.lives == 1, self.lives == 0

    def debuff(self, n: int) -> int:
        """How much of a debuff sticks."""
        if n and self.artifact:
            self.artifact -= 1
            return 0
        return n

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
        self.double_by = 2
        self.relics = NONE
        self.skills = self.played = 0  # this turn, as attacks
        self.spent = False  # a card was exhausted this turn
        self.ashes = 0  # cards exhausted this fight
        self.hurt_now = False  # HP was lost this turn
        self.sheltered, self.reflect = False, 0  # Colossus, Flame Barrier this turn
        self.free, self.twice = False, 0  # the next Attack costs nothing; so many Attacks are played twice
        self.bombs: list[tuple[int, int]] = []  # The Bomb: (turn at whose end it goes off, damage)
        self.rage = 0  # Rage: block for each Attack this turn
        self.power_cards = 0  # Powers played this fight
        self.lasting: tuple[str, ...] = ()  # those played since the turns are played on
        self.flower = 0  # Happy Flower: turns since its last energy
        self.puzzle = True  # Centennial Puzzle has not acted yet
        self.clay = 0  # Self-Forming Clay: block for the next turn
        self.next_energy = self.next_draw = 0  # what this turn earned for the next one
        self.taint = 0  # Tainted since the intents were read
        self.curses: dict[str, int] = {}  # CURSES the player has
        self.ringing = False  # only one card can be played this turn
        self.sandpit = 0  # The Insatiable: turns until the player is eaten
        self.hex = False  # Hex: what is left in hand at the end of the turn is exhausted, while the Spectral Knight lives
        self.keeping = 0  # at the end of so many turns the hand stays (Stable Serum)
        self.vigor = 0  # more damage for the next Attack
        self.chained = 0  # Chains of Binding: so many of the first cards drawn are Bound
        self.bound_used = False  # this turn's one Bound card was played
        self.wither = 0  # Withering Presence: the damage of a Wither in hand at the end of the turn
        self.withered = 0  # cards played since the last one
        self.gas = 0  # a Gas Bomb that explodes at the end of this turn
        self.cut = 0  # Max HP lost
        self.robbed = 0  # cards an enemy got away with
        self.late: list[str] = []  # cards put into the hand by the enemies' turn
        self.facing: Foe | None = None  # of the enemies with Back Attack, the one the player looks at
        self.turn = 0

    def fork(self, rng: random.Random) -> "Fight":
        n = Fight.__new__(Fight)
        n.__dict__.update(self.__dict__)
        n.rng, n.foes, n.powers = rng, [f.copy() for f in self.foes], dict(self.powers)
        n.facing = next((b for a, b in zip(self.foes, n.foes) if a is self.facing), None)
        n.hand, n.draw, n.discard, n.late = list(self.hand), list(self.draw), list(self.discard), list(self.late)
        return n

    @property
    def over(self) -> bool:
        left = [f for f in self.foes if f.hp > 0 or f.fuse or f.lives]
        return self.hp <= 0 or not left or all(f.minion for f in left) and any(not f.minion for f in self.foes)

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
        self.spent = self.hurt_now = self.sheltered = self.free = False
        self.reflect = self.twice = 0
        self.strength += self.tendered
        self.dexterity += self.tendered
        self.tendered = 0
        if self.double_in:
            self.double_in -= 1
        if not self.keeps_block and t != r.keeps_turn:
            self.block = min(self.block, r.keeps_block)
        if self.powers.get("mantle"):
            self.hp -= 1
            self.gain_block(self.powers["mantle"])
            self.bled()
        if n := self.powers.get("inferno"):
            self.hp -= math.ceil(n / 9)  # 1 for each copy in play (6 or 9 each): 15 took 2 HP (run 22)
            self.bled()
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
        for f in self.foes:
            if wall := max((o.rampart for o in self.foes if o.hp > 0), default=0):
                f.block += wall if (f.m or {}).get("id") == "turret_operator" and f.hp > 0 else 0
        kept = len(self.hand)
        self.pull(cards)
        for i in range(kept, min(len(self.hand), kept + self.chained)):
            self.bind(i)
        for n in self.late:
            self.hand.append(n) if len(self.hand) < 10 else self.discard.append(n)
        self.bound_used, self.late = False, []
        while "Enthralled" in self.hand:  # costs 2 and has to go before any other card
            if self.energy < 2:
                self.energy = 0
                break
            self.energy -= 2
            self.hand.remove("Enthralled")
            self.discard.append("Enthralled")

    def bind(self, i: int) -> None:
        name = self.hand[i]
        self.hand[i] = name + BOUND
        self.rules = {**self.rules, name + BOUND: self.rules[name]}

    def add(self, card: str, n: int, pile: list[str]) -> None:
        """Cards that an enemy adds."""
        if card not in self.rules:
            rule = CardRule(Effects(kind="Status", unplayable=True, known=True, end_hurt=self.wither or 3), None) if (
                card == "Wither") else card_rule(card)
            if rule is None:
                return
            self.rules = {**self.rules, card: rule}
        pile += [card] * n

    def gain_block(self, n: int, card: bool = False) -> None:
        if card and n:
            twice = self.powers.get("double") and not self.doubled
            self.doubled = True
            n = 2 * n if twice else n
            if self.double_in == 0:
                n, self.double_in, self.double_by = self.double_by * n, self.double_every or None, 2
        self.block += n
        foes = [f for f in self.foes if f.hp > 0]
        if n and foes and self.powers.get("jugger"):
            self.hurt(self.rng.choice(foes), self.powers["jugger"])

    def hurt(self, f: Foe, d: int) -> None:
        d = min(d, 1) if f.ghost else d
        soak = min(f.block, d)
        f.block -= soak
        d -= soak
        if f.burrowed and soak and not f.block:
            f.burrowed, f.shown, f.state = False, None, DIZZY
        if d and f.slippery:
            d, f.slippery = 1, f.slippery - 1
        d = min(d, f.cap) if f.cap else d
        if f.shell:
            d = min(d, f.shell_left)
            f.shell_left -= d
        if f.hp <= 0:
            return
        f.hp -= d
        if f.stun and 0 < f.hp <= f.stun:
            f.stun, f.shown, f.state = 0, None, STUN
            f.strength = 0 if f.plow else f.strength
        if f.hp <= 0:
            for o in self.foes:
                if o.ravenous and o.hp > 0:
                    o.dazed, o.shown, o.strength = True, None, o.strength + o.ravenous
            if f.stole:
                setattr(self, f.possess, getattr(self, f.possess) + f.stole)
                f.stole = 0
            if f.stock:
                self.foes = self.foes + [restock(f)]
                f.stock = 0
            if f.comes:
                self.foes = self.foes + [brood(n) for n in f.comes]
                f.comes = ()
        if f.hp <= 0 and f.crab:
            for o in self.foes:
                if o.crab and o.hp > 0:
                    o.strength, o.block = o.strength + CRAB_RAGE[0], o.block + CRAB_RAGE[1]
                    o.shown = (o.shown[0] + CRAB_RAGE[0], o.shown[1]) if o.shown and o.shown[0] else o.shown
        if f.hp <= 0 and f.brood:
            self.foes = self.foes + [brood() for _ in range(f.brood)]
            f.brood = 0
        if f.asleep and d:
            f.asleep, f.dazed, f.plating = 0, True, 0  # waking takes its Plating away
        if f.hp <= 0 and f.steam and not f.fuse:
            f.fuse = 2  # it does nothing this turn and explodes at the end of the next one
        if f.hp <= 0 and f.back and not f.gone:
            f.gone = BACK_IN

    def face(self, front: Foe | None) -> None:
        """The player turns to the enemy a card is aimed at, or to the last one that hits from behind."""
        pair = [f for f in self.foes if f.flank and f.hp > 0]
        front = pair[0] if len(pair) == 1 else front if front in pair else None
        if front is None or front is self.facing:
            return
        for f in pair:  # the numbers on screen were for the other side, or it is not known for which (as in the planner)
            by = (1 / BEHIND if f is front else BEHIND) if self.facing is not None else (
                (1 + 1 / BEHIND) / 2 if f is front else (1 + BEHIND) / 2)
            if f.shown:
                f.shown = (round(f.shown[0] * by), f.shown[1])
        self.facing = front

    def relic_hits(self, g: Gain) -> None:
        for f in self.foes:
            if g.all and f.hp > 0:
                self.hurt(f, g.all)
        for d in g.one:
            alive = [f for f in self.foes if f.hp > 0]
            if alive:
                self.hurt(self.rng.choice(alive), d)

    def bled(self) -> None:
        """The player lost HP on their own turn: Rupture and Inferno."""
        self.hurt_now = True
        self.strength += self.powers.get("rupture", 0)
        for f in self.foes if self.powers.get("inferno") else ():
            if f.hp > 0:
                self.hurt(f, self.powers["inferno"])

    def picked(self, e: Effects, name: str) -> list[str]:
        """The cards of the hand that a card exhausts one by one, taken out of it: the least useful ones."""
        out = []
        for _ in range(min(exhausts_picked(e), len(self.hand))):
            def use(n: str) -> int:
                r = self.rules.get(n)
                return 0 if r is None or r.effects.unplayable else 1 if n.startswith("Strike") else 2 if n.startswith("Defend") else 3
            out.append(self.rng.choice(self.hand) if "at random" in e.text else min(self.hand, key=use))
            self.hand.remove(out[-1])
        return out

    def daze(self, n: int) -> None:
        self.rules = {**self.rules, DAZED: CardRule(Effects(kind="Status", unplayable=True, known=True), None)}
        for _ in range(n):
            self.draw.insert(self.rng.randrange(len(self.draw) + 1), DAZED)

    def lost(self, n: int) -> None:
        """The player lost HP."""
        n = max(0, n - self.relics.less_loss)
        self.hp -= n
        if n > 0:
            self.hurt_now = True
            self.clay = self.relics.hurt_block
            if self.puzzle and self.relics.hurt_draw:
                self.puzzle = False
                self.next_draw += self.relics.hurt_draw  # drawn while the enemies act: in hand next turn

    def _live(self, e: Effects, name: str = "") -> Effects:
        """The card as the game shows it now, with Strength, Weak, Dexterity and Frail counted."""
        if not (e.damage or e.block):
            return e
        name = name.rstrip(BOUND)
        more = (self.relics.strike_damage if "Strike" in name else 0) + (
            self.relics.upgraded_damage if name.endswith("+") and e.kind == "Attack" else 0)
        more += self.vigor if e.kind == "Attack" else 0
        damage = max(0, e.damage + self.strength + more) if e.damage else 0
        block = max(0, e.block + self.dexterity + e.strength_block * self.strength) if e.block else 0
        more = max(0, e.spent_block + self.dexterity) if e.spent_block else 0
        return replace(e, replay=e.replay + bool(self.twice and e.kind == "Attack"), damage=int(damage * 0.75) if self.weak else damage,
                       block=int(block * 0.75) if self.frail else block,
                       spent_block=int(more * 0.75) if self.frail else more)

    def attack(self, f: Foe) -> tuple[int, int]:
        damage, hits = self._attack(f)
        return damage + self.taint if damage else 0, hits

    def _attack(self, f: Foe) -> tuple[int, int]:
        if f.asleep or f.dazed:
            return 0, 1
        if f.shown is not None:
            return max(0, f.shown[0] - f.sapped), f.shown[1]
        more = (0.75 if f.weak else 1.0) * (1.5 if self.vuln else 1.0)
        more *= BEHIND if f.flank and self.facing not in (None, f) else 1.0
        if f.m is None:
            return 0, 1
        if f.state is None:  # its order is not known: the average of its moves
            sizes = [(x.get("damage") or 10) * (x.get("hits") or 1) if is_attack(x) else 0 for x in f.m.get("moves") or []]
            return max(0, int((sum(sizes) / len(sizes) + f.strength - f.sapped) * more)) if sizes else 0, 1
        x = _move(f.m, f.state)
        return (max(0, int(((x.get("damage") or 10) + f.used * (x.get("damage_growth") or 0) + f.strength - f.sapped) * more)), (x.get("hits") or 1) + (f.used if x.get("grows") else 0)) if is_attack(x) else (0, 1)

    def cost(self, r: CardRule) -> int | None:
        if self.powers.get("corrupt") and r.effects.kind == "Skill" and not r.x_cost and r.cost is not None:
            return 0
        return r.cost if r.cost is None else max(0, r.cost - r.effects.cheaper * self.attacks)

    def view(self) -> Combat:
        """The fight as the bot reads it."""
        hand = []
        for n in self.hand:
            r = self.rules[n]
            hand.append(Card(n, 0 if self.free and r.effects.kind == "Attack" and r.cost else self.cost(r), 0.0, 0.0, self._live(r.effects, n), r.x_cost, n.endswith(BOUND)))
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
                                                        ("Personal Hive", f.hive), ("Skittish", f.calm), ("Reattach", f.back), ("Slippery", f.slippery),
                                                        ("Hard to Kill", f.cap), ("Plow", f.stun), ("Minion", f.minion),
                                                        ("Crab Rage", f.crab), ("Slow", f.slow), ("Infested", f.brood),
                                                        ("Back Attack", f.flank), ("Artifact", f.artifact),
                                                        ("Enrage", f.enrage), ("Adaptable", f.lives), ("Curl Up", f.curl),
                                                        ("Flutter", f.flutter), ("Soar", f.soar), ("Burrowed", f.burrowed),
                                                        ("Illusion", f.unreal), ("Surprise", bool(f.comes)), ("Stock", f.stock), ("Ravenous", f.ravenous), ("Galvanic", f.galvanic),
                                                        ("Constricts", f.binds), ("Imbalanced", f.imbalanced)) if n}
                              | ({"Hardened Shell": f.shell_left} if f.shell else {})))
        return Combat(self.hp, self.max_hp, self.block, self.energy, self.max_energy, self.turn, hand, foes,
                      statuses={**self.curses, **{k: n for k, n in (("Strength", self.strength), ("Weak", self.weak),
                                                                    ("Barricade", self.keeps_block)) if n},
                                **{POWERS[k][1]: self.powers[k] for k in TURN if self.powers.get(k)}, **({"Ringing": 1} if self.ringing else {}),
                                **({"Sandpit": self.sandpit} if self.sandpit else {}), **({KEEPS_HAND: self.keeping} if self.keeping else {}),
                                **({"Vigor": self.vigor} if self.vigor else {})}, tender=self.tender, double_in=self.double_in,
                      unmovable=bool(self.powers.get("double")), guarded=self.doubled,
                      double_every=self.double_every, double_by=self.double_by, relics=self.relics, attacks=self.attacks, skills=self.skills,
                      played=self.played, powers=self.power_cards, exhausted=self.spent, rage=self.rage,
                      ashes=self.ashes, hurt=self.hurt_now, sheltered=self.sheltered, reflect=self.reflect,
                      bound_used=self.bound_used, wither=self.wither, withered=self.withered, gas=self.gas,
                      facing=next((j for j, f in enumerate(self.foes) if f is self.facing), None))

    def play(self, i: int, target: int | None) -> bool:
        """One card. True if it drew cards."""
        name = self.hand.pop(i)
        r = self.rules[name]
        e = self._live(r.effects, name)
        if name.endswith(BOUND):
            name, self.bound_used = name.rstrip(BOUND), True
        if e.slam:
            e = replace(e, damage=int(max(0, self.block + self.strength) * (0.75 if self.weak else 1)))
        hits, cost = e.hits, 0 if self.free and e.kind == "Attack" else self.cost(r) or 0
        if e.kind == "Attack":
            self.free, self.twice, self.vigor = e.next_free, max(0, self.twice - 1), 0
        self.twice += e.next_twice
        self.sheltered |= e.shelter
        self.reflect += e.reflect
        self.bombs = self.bombs + [(self.turn + 2, e.bomb)] if e.bomb else self.bombs
        self.hp = min(self.max_hp, self.hp + e.heal)
        alive = sum(f.hp > 0 for f in self.foes)
        if r.x_cost:
            hits, self.energy = max(1, e.hits) * (self.energy + self.relics.x_more), 0
        elif e.hurt_hits and self.hurt_now:
            hits, self.energy = e.hurt_hits, self.energy - cost
        else:
            self.energy -= cost
        gone = [n for n in self.hand if e.exhausts_hand == "all" or self.rules[n].effects.kind != "Attack"] if e.exhausts_hand else []
        for n in gone:
            self.hand.remove(n)
        times = len(gone) if e.per_exhausted else 1
        hits = hits * times if e.damage else hits
        gives = e.energy + (e.spent_energy if self.spent else 0) + e.attack_energy * sum(
            self.rules[n].effects.kind == "Attack" for n in self.hand)
        shield = e.block * times + (e.spent_block if self.spent else 0) + (self.block if e.doubles_block else 0)
        gone += self.picked(e, name)
        burns = r.exhausts or bool(self.powers.get("corrupt")) and e.kind == "Skill"
        cruel = self.powers.get("cruel", 0) / 100
        gives += sum(self.rules[n].effects.left_energy for n in gone if n in self.rules)
        if e.needs_ashes > self.ashes:
            hits = 0
        self.spent |= bool(gone) or burns
        self.ashes += len(gone) + burns
        attacks, skills = self.attacks, self.skills  # before this card
        self.attacks += e.plays * (e.kind == "Attack")
        self.skills += e.plays * (e.kind == "Skill")
        self.power_cards += e.kind == "Power"
        self.lasting += (name,) if e.kind == "Power" else ()
        self.played += 1
        if e.self_loss and not (self.relics.first_loss_free and not self.hurt_now):
            self.hp -= max(0, e.self_loss - self.relics.less_loss)
        self.hurt_now |= bool(e.self_loss)
        hit = [f for f in self.foes if f.hp > 0] if e.all_enemies else [self.foes[target]] if target is not None else []
        self.face(self.foes[target] if target is not None else None)
        was = {id(f): f.hp for f in hit}
        told = 0  # times it applied Vulnerable
        for f in hit * e.plays:
            twice = 2 if e.twice_vulnerable and f.vuln else 1
            for _ in range(hits * twice if e.damage else 0):
                if f.hp > 0:
                    d = int((e.damage + e.vuln_damage * f.vuln * (0.75 if self.weak else 1)) * (1.5 + self.relics.vulnerable + cruel if f.vuln else 1) * (1 + 0.1 * (self.played - 1) * f.slow) + 1e-9)
                    d = d // 2 if (f.flutter or f.soar) and e.kind != "Potion" else d
                    self.hurt(f, max(d, f.block + self.relics.boot) if d > f.block else d)
                    if f.flutter and e.kind == "Attack":
                        f.flutter -= 1
                        if not f.flutter:
                            f.dazed, f.shown = True, None
                    if f.hive and e.kind == "Attack":
                        self.daze(f.hive)
                    if f.thorns and e.kind != "Potion":
                        soak = min(self.block, f.thorns)
                        self.block -= soak
                        self.lost(f.thorns - soak)
            if e.damage:  # Skittish: once the whole card has hit
                f.block, f.calm, f.curl = f.block + f.calm + (f.curl if f.hp < was.get(id(f), 0) else 0), 0, (
                    0 if f.hp < was.get(id(f), 0) else f.curl)
            self.strength += e.vuln_strength * f.vuln
            laid = f.debuff(e.vulnerable)
            f.vuln += laid
            told += bool(laid)
            f.weak += f.debuff(e.weak)
            f.sapped += f.debuff(e.saps)
        for _ in range(e.plays):
            self.gain_block(0 if self.curses.get("No Block") else shield, card=True)
            if e.kind == "Skill":
                self.taint += sum(f.spark for f in self.foes if f.hp > 0)
                for f in self.foes:
                    if f.enrage and f.hp > 0:
                        f.strength += f.enrage
                        if f.shown and f.shown[0]:
                            f.shown = (f.shown[0] + int(f.enrage * (1.5 if self.vuln else 1)), f.shown[1])
            if e.kind == "Attack":
                self.gain_block(self.rage)
            if e.kind == "Power" and (shock := max((f.galvanic for f in self.foes if f.hp > 0), default=0)):
                soak = min(self.block, shock)
                self.block -= soak
                self.lost(shock - soak)
        self.face(None)  # one of the two may be dead now
        self.rage += e.rage
        self.strength += e.strength
        if e.self_loss:
            self.bled()
        for k, n in r.powers:
            self.powers[k] = self.powers.get(k, 0) + n
        self.energy += gives
        self.keeps_block |= name.startswith("Barricade")
        if name.startswith("Anger"):
            self.discard.append(name)
        if e.escape:
            self.sandpit += e.escape
            dearer = name + "'"  # this copy costs 1 more from now on
            self.rules = {**self.rules, dearer: replace(r, cost=cost + 1)}
            name = dearer
        if e.kind != "Power" and not burns:
            self.discard.append(name)
        for _ in range(len(gone) + burns if self.powers.get("ash") else 0):  # one by one: Juggernaut hits for each
            self.gain_block(self.powers["ash"])
        if self.tender:
            self.strength, self.dexterity, self.tendered = self.strength - 1, self.dexterity - 1, self.tendered + 1
        more = self.powers.get("embrace", 0) * (len(gone) + burns) + self.powers.get("vicious", 0) * told  # also by relics
        for n in range(1, e.plays + 1):
            g = after_card(self.relics, e.kind, hits if r.x_cost else cost, len(gone) + burns if n == 1 else 0,
                           attacks + n, skills + n, self.power_cards)
            if g:
                self.gain_block(g.block)
                self.strength += g.strength
                self.dexterity += g.dexterity
                self.relic_hits(g)
                more += g.draw
        if self.relics.kill_energy and (n := alive - sum(f.hp > 0 for f in self.foes)) > 0:
            self.energy, more = self.energy + n, more + n
        if self.wither and e.kind != "Potion":
            self.withered += 1
            if self.withered == WITHER_EVERY:
                self.withered = 0
                self.add("Wither", 1, self.hand if len(self.hand) < 10 else self.discard)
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
        held = [self.rules[n].effects for n in self.hand if n in self.rules]
        self.hand = [n.rstrip(BOUND) for n in self.hand if n != DAZED]  # Ethereal
        if self.hex and any(f.hp > 0 and (f.m or {}).get("id") == "spectral_knight" for f in self.foes):
            self.hand = []  # so is every other card now
        if not (r.keeps_hand or self.keeping or r.keeps_first and self.turn == 1):
            self.discard += self.hand
            self.hand = []
        self.keeping = max(0, self.keeping - 1)
        attacks = [(f, d, h) for f in self.foes if f.hp > 0 for d, h in [self.attack(f)]]
        self.vuln, self.weak, self.frail = (max(0, n - 1) for n in (self.vuln, self.weak, self.frail))
        if self.powers.get("plating"):
            self.gain_block(self.powers["plating"])
            self.powers["plating"] -= 1
        self.taint, self.ringing = 0, False
        if burn := self.curses.get("Disintegration", 0):
            soak = min(self.block, burn)
            self.block -= soak
            self.lost(burn - soak)
        hurt = sum(e.end_hurt for e in held) + (  # Burn, Wither, Constrict: block stops them; Beckon: it does not
            self.curses.get("Constrict", 0) if any(f.binds and f.hp > 0 for f in self.foes) else 0) + (
            self.gas if any(f.hp > 0 for f in self.foes) else 0)
        self.gas = 0
        if hurt or any(e.end_loss or e.loss_per_card for e in held):
            soak = min(self.block, hurt)
            self.block -= soak
            if more := hurt - soak + sum(e.end_loss + e.loss_per_card * len(held) for e in held):
                self.lost(more)
        for f in self.foes:
            f.fuse -= f.fuse > 0
            if f.steam and f.hp <= 0 and not f.fuse:  # it explodes now
                self.hp -= max(0, f.steam - self.block)
                self.block, f.steam = max(0, self.block - f.steam), 0
        for f, _, _ in attacks:
            f.block = f.block if f.burrowed else 0
        for f in self.foes:
            f.calm, f.shell_left, f.sapped = f.skittish, f.shell, 0
        for _, n in [b for b in self.bombs if b[0] <= self.turn]:
            for f in self.foes:
                if f.hp > 0:
                    self.hurt(f, n)
        self.bombs = [b for b in self.bombs if b[0] > self.turn]
        new: list[int] = []  # the Sandpit that begins now
        for f, damage, hits in attacks:
            through = False
            damage = damage // 2 if self.sheltered and f.vuln else damage
            for _ in range(hits if damage else 0):
                soak = min(self.block, damage)
                self.block -= soak
                hit = damage - soak
                if self.reflect:
                    self.hurt(f, self.reflect)
                    if f.hp <= 0:
                        break
                self.lost(min(hit, max(0, r.most_loss - (before - self.hp))) if r.most_loss else hit)
                if hit:
                    through = True
                    f.strength += f.suck
                    if f.cuts:
                        self.cut += f.cuts
                        self.max_hp -= f.cuts
                        self.hp = min(self.hp, self.max_hp)
                if hit and f.stabs:
                    self.add("Wound", 1, self.discard)
            f.shown = None
            f.soar &= not damage
            f.strength += f.grow
            if f.leaves:
                f.leaves -= 1
                if not f.leaves:  # it is gone with the card
                    f.hp, self.robbed = 0, self.robbed + 1
                    continue
            if f.plating:  # seen: 8, 8, 7, 6 on turns 1 to 4, each with as much block
                f.plating -= self.turn >= 2
                f.block += f.plating
            quiet, slept = f.asleep or f.dazed, f.asleep
            f.dazed, f.asleep = False, max(0, f.asleep - 1)
            if slept and not f.asleep:
                f.plating = 0  # waking takes it away; this turn's block stays (Slumbering Beetle)
            ghost = f.ghost
            f.vuln, f.weak, f.ghost = max(0, f.vuln - 1), max(0, f.weak - 1), max(0, f.ghost - 1)
            if f.nemesis and not ghost:
                f.ghost = 1
            if f.state == BURN_BRIGHT and not any(o.minion and o.hp > 0 for o in self.foes):
                f.state = ENRAGED
            if f.state == BLOAT and f.hp > 0 and not quiet:
                self.gas = GAS
            if f.m is not None and f.state is not None and not quiet:
                effects = _move(f.m, f.state).get("effects") or []
                self._effects(f, effects)
                new += [q.get("amount") or 4 for q in effects if q.get("power") == "Sandpit"]
                after = _enter(f.m, _states(f.m).get(f.state, {}).get("next"), f.state)
                f.used += any(q.get("grows") for q in effects) or any(_move(f.m, f.state).get(k) for k in ("grows", "damage_growth"))
                if BURN_BRIGHT in after and len(after) > 1:  # the Queen: it depends on her Amalgam
                    after = {BURN_BRIGHT} if any(o.minion and o.hp > 0 for o in self.foes) else after - {BURN_BRIGHT}
                if f.state in (FLEES, EXPLODES):
                    f.hp = 0
                if f.rampart and after:  # a Living Shield alone attacks harder
                    after = {"SHIELD_SLAM_MOVE" if any(o is not f and o.hp > 0 for o in self.foes) else "SMASH_MOVE"} & set(_states(f.m)) or after
                f.state = self.rng.choice(sorted(after)) if after else None
                if f.imbalanced and damage and not through:
                    f.state = DIZZY
        for f in self.foes:
            if f.unreal and f.hp <= 0 and not self.over:
                f.hp, f.block, f.strength, f.vuln, f.weak = f.max_hp, 0, 0, 0, 0
            if f.lives and f.hp <= 0:
                next_hp = f.m["lives"][str(f.max_hp)][0]
                f.hp = f.max_hp = next_hp
                f.block = f.strength = f.vuln = f.weak = f.used = f.ghost = 0
                f.state = life(f.m, next_hp)[1]
                f.begin_life()
            f.gone -= f.gone > 0
            if f.back and f.hp <= 0 and not f.gone and not self.over:
                f.hp, f.block, f.strength, f.vuln, f.weak = f.back, 0, 0, 0, 0
                f.state = self.rng.choice(sorted(_enter(f.m, _order(f.m).get("initial"))) or [None])
        if self.sandpit and not self.over:
            self.sandpit -= 1
            if not self.sandpit:
                self.hp = 0  # eaten
        for q in new:
            self.sandpit = q
            self.add_escapes(ESCAPES, self.discard)
            self.add_escapes(ESCAPES, self.draw)
            self.rng.shuffle(self.draw)
        if self.hp > 0:
            self.start_turn()

    def add_escapes(self, n: int, pile: list[str]) -> None:
        self.rules = {ESCAPE: card_rule(ESCAPE) or CardRule(Effects(kind="Status", escape=1, known=True), 1), **self.rules}
        pile += [ESCAPE] * n

    def _effects(self, f: Foe, effects: list[dict]) -> None:
        for q in effects:
            n, power, on = q.get("amount") or 0, q.get("power"), q.get("target")
            if q.get("type") == "gain_block":
                f.block += n
            elif q.get("type") == "add_card" and q.get("card") != ESCAPE:
                self.add(q["card"], q.get("count") or 1, {"Hand": self.late, "Draw": self.draw}.get(q.get("pile"), self.discard))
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
            elif on == "self" and power == "Flutter":
                f.flutter = n
            elif on == "self" and power == "Soar":
                f.soar = True
            elif on == "self" and power == "Burrowed":
                f.burrowed = True
            elif on == "player" and power == "Constrict":
                self.curses = {**self.curses, power: self.curses.get(power, 0) + n}
            elif on == "self" and power == "Plow":
                f.stun, f.plow = n, True
            elif on == "player" and power == "Ringing":
                self.ringing = True
            elif on == "player" and power == "Tender":
                self.tender = True
            elif on == "player" and power == "Hex":
                self.hex = True
            elif on == "player" and power == "Chains of Binding":
                self.chained = n
            elif on == "minion" and power == "Strength":
                for o in self.foes:
                    o.strength += n * (o.minion and o.hp > 0)
            elif on == "self" and power == "Ritual":
                f.grow += n  # from the end of its next turn on, every turn (Devoted Sculptor: 9, 9 Strength on turn 3)
            elif on == "self" and power == "Strength":
                f.strength += n + (f.used if q.get("grows") else 0)
                if q.get("grows") and self.wither:  # Increasing Intensity: every Wither hurts more from now on
                    self.wither += WITHER_STEP
                    self.rules = {k: replace(r, effects=replace(r.effects, end_hurt=r.effects.end_hurt + WITHER_STEP))
                                  if k.startswith("Wither") else r for k, r in self.rules.items()}
            elif on == "player" and power in ("Weak", "Vulnerable", "Frail", "Strength", "Dexterity"):
                a = {"Vulnerable": "vuln"}.get(power, power.lower())
                setattr(self, a, getattr(self, a) + n)
                if a == f.possess and n < 0:
                    f.stole -= n

    def follow(self, p: Plan) -> None:
        """Play a plan until something is drawn or dies; an empty plan ends the turn."""
        plays = [(self.hand[a.card], a.target) for a in p.actions]
        if not plays:
            self.end_turn()
        for name, t in plays:
            if t is not None and self.foes[t].hp <= 0 and not self.foes[t].fuse:
                return
            if name not in self.hand:  # exhausted by a card before it
                return
            if self.play(self.hand.index(name), t) or self.over:
                return


def brood(name: str = BROOD) -> Foe:
    """One of the enemies that come out of another one: it does nothing on the turn it appears."""
    m = cx.monster(name)
    hp = ((m or {}).get("hp") or {}).get("min") or (BROOD_HP if name == BROOD else 11)
    f = Foe(m, hp, hp, {"Sneaky Gremlin": "TACKLE_MOVE", "Fat Gremlin": FLEES}.get(name))
    f.dazed = True
    return f


def restock(f: Foe) -> Foe:
    """The Axebot that takes the place of a dead one."""
    n = Foe(f.m, f.max_hp + STOCK_HP, f.max_hp + STOCK_HP, BOOT_UP)
    n.stock = f.stock - 1
    boot = next((q.get("amount") or 0 for q in _move(f.m, BOOT_UP).get("effects") or [] if q.get("power") == "Strength"), 0)
    n.strength = boot * (starts_with(f.m, "Stock") - f.stock)  # Boot Up gives 3 the first time and 6 the second (run 21)
    return n


def _behind(f: Foe) -> int:
    """The HP of those that come once this one is dead."""
    return (f.brood * brood().hp if f.brood else 0) + sum(brood(n).hp for n in f.comes if n != "Fat Gremlin") + sum(
        f.max_hp + STOCK_HP * k for k in range(1, f.stock + 1))


def hand_stays(c: Combat) -> bool:
    return bool(c.statuses.get(KEEPS_HAND) or c.relics.keeps_hand or c.relics.keeps_first and c.turn == 1)


def choices(c: Combat, options: list[Plan]) -> list[Plan]:
    """The planner's best turn first, then different ones."""
    plans = list(options[:3])
    for w in WEIGHTS:
        plans.append(plan_turn(c, hp_weight=w))
    if any(h.effects and h.effects.kind == "Power" for h in c.hand):
        plans.append(plan_turn(c, power_weight=POWER_WEIGHT))
        if long_and_early(c) and not any(c.hand[a.card].effects.kind == "Power" for p in plans for a in p.actions):
            p = plan_turn(c, power_weight=100 * POWER_WEIGHT)
            if power_first(c, p, plans):  # the user's rule: nothing more could be blocked, so it is compared (run 8, 2026-12-30)
                plans.append(p)
    if c.statuses.get("Sandpit") and any(h.effects and h.effects.escape for h in c.hand):
        plans.append(plan_turn(replace(c, statuses={**c.statuses, "Sandpit": 1})))  # the best turn with Frantic Escape in it
    if any(e.statuses.get("Reattach") for e in c.enemies):
        plans += [plan_turn(c, hp_weight=w, revive_cost=REVIVE_WEIGHT) for w in (HP_LOSS_WEIGHT, *WEIGHTS)]
    out = {}
    for p in plans:
        out.setdefault(tuple(sorted((c.hand[a.card].name, a.target or 0) for a in p.actions)), p)
    return list(out.values())


def _to_come(f: Foe) -> int:
    """The HP of the lives after this one."""
    n, k = 0, str(f.max_hp)
    lives = (f.m or {}).get("lives") or {}
    while k in lives:
        n, k = n + lives[k][0], str(lives[k][0])
    return n


def _owed(foes: list[Foe]) -> int:
    """The HP that must still be taken from the enemies. Minions leave without a fight when the others are dead."""
    lead = any(not x.minion for x in foes)
    return sum((max(0, x.hp) or x.back) + (x.slippery * SLIP_HP if x.hp > 0 else 0) + _behind(x) + _to_come(x)
               for x in foes if not (x.minion and lead) and x.state != FLEES) + int(
        AMALGAM * sum(max(0, x.hp) for x in foes if (x.m or {}).get("id") == "torch_head_amalgam") if lead else 0)


def still_to_come(f: Fight) -> float:
    """The HP that the rest of the fight will still cost. Strength and the Powers in play shorten it or soften it: without
    that, Demon Form lost to a single Pommel Strike against an enemy with 225 HP (run 16)."""
    left = _owed(f.foes)
    if not left:
        return 0.0
    p = f.powers
    gain = p.get("strength", 0) + f.relics.each_strength
    each = PACE * (1 + p.get("energy", 0) / f.max_energy) + 2 * p.get("jugger", 0)
    burnt = 0.0  # cards exhausted in a usual turn
    shields = 0.0  # HP that the Skills still to be played for nothing under Corruption will save
    corrupt = bool(p.get("corrupt"))
    if corrupt or any(p.get(k) for k in TURN if k not in BURNING):
        cards = [f.rules[n] for n in f.draw + f.discard + f.hand if f.rules.get(n)]
        hand = 5 / max(5, len(cards))  # the share of the deck seen in a turn
        burnt = hand * sum(r.exhausts + 2 * bool(r.effects.exhausts_hand) + exhausts_picked(r.effects) for r in cards) * PLAYED
        losses = bool(p.get("mantle")) + bool(p.get("inferno")) + hand * sum(r.effects.self_loss > 0 for r in cards) * PLAYED
        if corrupt:
            skills = [r.effects.block for r in cards if r.effects.kind == "Skill" and not r.exhausts]
            burnt += hand * len(skills)
            each *= FREE_SKILLS
            shields = SHIELD * (sum(skills) + p.get("ash", 0) * len(skills))
        gain += p.get("rupture", 0) * losses
        each = each * (1 + p.get("cruel", 0) / 100 * EXPOSED) + p.get("inferno", 0) * losses + DRAWN * (
            p.get("embrace", 0) * burnt * corrupt + p.get("vicious", 0) / 2)
    pace, turns, hp = max(PACE / 2, each + HITS * (f.strength + f.tendered)), 0.0, float(left)
    while hp > pace and turns < 40:
        hp, turns, pace = hp - pace, turns + 1, pace + HITS * gain
    turns += hp / pace
    usual = FOE_HP * PACE  # HP lost in a usual turn
    block = 0.5 * p.get("mantle", 0) + 2 * bool(p.get("double")) + p.get("ash", 0) * (burnt if corrupt else 0.5)
    soft = sum(1 for n in f.lasting if (not f.rules[n].powers or not corrupt and f.rules[n].powers[0][0] == "embrace") and not f.rules[n].effects.strength) * POWER_LEFT
    if f.keeps_block:
        turns -= min(turns / 2, KEPT * f.block / usual)
    cost = turns * max(usual / 2, usual - 0.5 * block) * max(0.7, 1 - soft)
    return cost - min(cost / 2, shields)


def play_on(start: Fight, first: Plan, rng: random.Random, end: float | None = None) -> tuple[float, bool] | None:
    """(what the turn costs over the next turns, whether the player died). None if the time.time() end passed before that."""
    f = start.fork(rng)
    f.rng.shuffle(f.draw)
    f.follow(first)
    steps = 0
    while not f.over and f.turn - start.turn < TURNS and steps < 30:
        if end is not None and time.time() > end:
            return None
        f.follow(plan_turn(f.view()))
        steps += 1
    left = 0 if f.over and f.hp > 0 else still_to_come(f)
    owed = max((x.steam for x in f.foes), default=0) - BLOCK_TURN
    dead = f.hp <= 0 or (f.turn > start.turn and f.hp <= owed)  # the explosion still to come would kill
    # a death pays for the enemies too, or it would look cheaper than a turn survived against a big boss
    lost = MAX_HP * (f.cut - start.cut) + ROBBED * (f.robbed - start.robbed)
    return start.hp - max(0, f.hp) + left + lost + (DEATH if dead else 0), dead


def _as_shown(f: Fight, c: Combat) -> None:
    """An enchanted card does more than its data says (run 17: Pommel Strike by 2): go by the number on the card in hand."""
    if c.tender:
        return
    for name, h in zip(f.hand, c.hand):
        r, e = f.rules.get(name), h.effects
        if r is None or e is None or e.notes or e.slam:
            continue
        now, new = f._live(r.effects, name), {}
        if e.damage > now.damage > 0:
            new["damage"] = r.effects.damage + (math.ceil(e.damage / 0.75) - math.ceil(now.damage / 0.75) if f.weak else e.damage - now.damage)
        if e.block > now.block > 0 and c.double_in is None and not c.unmovable:
            new["block"] = r.effects.block + (math.ceil(e.block / 0.75) - math.ceil(now.block / 0.75) if f.frail else e.block - now.block)
        if new:
            f.rules = {**f.rules, name: replace(r, effects=replace(r.effects, **new))}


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
        if h.effects is not None and h.effects.kind == "Power" and (now := powers_of(h.effects.text)):
            rules[h.name] = replace(rules[h.name], powers=now)  # the screen's number: the card file is older than the game
        if h.effects is not None and h.effects.exhaust and not rules[h.name].exhausts:
            rules[h.name] = replace(rules[h.name], exhausts=True)
    strikes = sum("Strike" in d.name for d in deck)
    for n, r in rules.items():  # Perfected Strike
        if r is not None and (m := re.search(r"(\d+) additional \S*damage for ALL your cards containing \W*Strike", r.effects.text)):
            rules[n] = replace(r, effects=replace(r.effects, damage=r.effects.damage + int(m.group(1)) * strikes))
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
        f.grow += e.statuses.get("Ritual", 0)
        f.thorns, f.spark = e.statuses.get("Thorns", 0), e.statuses.get("Vital Spark", 0)
        f.hive = e.statuses.get("Personal Hive", 0)
        f.calm = e.statuses.get("Skittish", 0)
        f.skittish = starts_with(f.m, "Skittish") or f.calm
        s = e.statuses
        f.slippery, f.cap, f.shell_left = s.get("Slippery", 0), s.get("Hard to Kill", 0), s.get("Hardened Shell", 0)
        f.shell = (starts_with(f.m, "Hardened Shell") or f.shell_left or 20) if "Hardened Shell" in s else 0
        f.artifact = s.get("Artifact", 0)
        f.stun, f.plow, f.flank = s.get("Plow", 0) or s.get("Shriek", 0), "Plow" in s, "Back Attack" in s
        f.minion, f.crab, f.slow, f.brood = "Minion" in s, "Crab Rage" in s, "Slow" in s, s.get("Infested", 0)
        if f.m and any(x.get("damage_growth") for x in f.m.get("moves") or []):  # Waterfall Giant: every fifth turn
            f.used = (c.turn - 1) // 5
        f.unreal, f.binds = "Illusion" in s, "Constricts" in s
        f.minion |= f.unreal
        f.curl, f.flutter, f.soar, f.burrowed = s.get("Curl Up", 0), s.get("Flutter", 0), "Soar" in s, "Burrowed" in s
        f.ravenous, f.galvanic, f.stock = s.get("Ravenous", 0), s.get("Galvanic", 0), s.get("Stock", 0)
        f.leaves, f.imbalanced = s.get("Escape Artist", 0), "Imbalanced" in s
        f.stole = max(0, s.get("Strength" if f.possess == "strength" else "Dexterity", 0)) if f.possess else 0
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
    f.double_in, f.double_every, f.double_by = c.double_in, c.double_every, c.double_by
    f.vuln, f.weak, f.frail = s.get("Vulnerable", 0), s.get("Weak", 0), s.get("Frail", 0)
    f.powers = in_play(s)
    if c.unmovable:
        f.powers["double"] = 1
    f.doubled = c.guarded
    f.keeps_block = "Barricade" in s
    f.curses = {k: s[k] for k in CURSES if s.get(k)}
    f.hand = [h.name for h in c.hand]
    f.ringing, f.sandpit, f.keeping = bool(s.get("Ringing")), s.get("Sandpit", 0), s.get(KEEPS_HAND, 0)
    if f.sandpit:  # each copy of Frantic Escape has its own cost; those that are not in hand are somewhere in the piles
        for i, h in enumerate(c.hand):
            if h.effects and h.effects.escape:
                f.hand[i] = f"{ESCAPE} {i}"
                f.rules = {**f.rules, f.hand[i]: CardRule(h.effects, h.cost)}
        if all(n in f.rules for n in f.hand):
            f.add_escapes(max(0, 2 * ESCAPES - sum(n.startswith(ESCAPE) for n in f.hand)), f.draw)
    f.hex, f.chained, f.bound_used = bool(s.get("Hex")), s.get("Chains of Binding", 0), c.bound_used
    f.wither, f.withered, f.gas = c.wither, c.withered, c.gas
    f.vigor, f.relics = s.get("Vigor", 0), c.relics
    _as_shown(f, c)
    for i, h in enumerate(c.hand):
        if h.bound and f.hand[i] in f.rules:
            f.bind(i)
    f.facing = f.foes[c.facing] if c.facing is not None else None
    f.skills, f.played, f.power_cards = c.skills, c.played, c.powers
    f.spent, f.rage, f.ashes, f.hurt_now = c.exhausted, c.rage, c.ashes, c.hurt
    f.sheltered, f.reflect = c.sheltered, c.reflect
    f.flower = rng.randrange(max(1, c.relics.third_energy))  # its count is not read
    f.puzzle = c.turn <= 2  # most likely it has acted by then
    f.attacks = max([c.attacks] + [(r.cost - h.cost) // r.effects.cheaper for h in c.hand
                           if (r := rules[h.name]).effects.cheaper and r.cost is not None and h.cost is not None])
    return f


def _taken(c: Combat, p: Plan) -> int:
    m = re.search(r"take (\d+) of", p.why)
    return (int(m[1]) if m else 0) + sum(c.hand[a.card].effects.self_loss for a in p.actions)


def long_and_early(c: Combat) -> bool:
    return c.turn <= 4 and sum(e.hp for e in c.enemies if e.hp > 0) >= LONG_FIGHT


def power_first(c: Combat, p: Plan, plans: list[Plan]) -> bool:
    """Whether this turn plays a Power early in a long fight and loses no more HP now than any other turn would."""
    return (long_and_early(c) and any(c.hand[a.card].effects.kind == "Power" for a in p.actions)
            and _taken(c, p) <= min(_taken(c, q) for q in plans))


def ranked(c: Combat, options: list[Plan], deck, states: list[set], names: list[str], seed: int = 0) -> list[Plan]:
    """The turns to choose from, the one that costs least over the next turns first. Unchanged when there is nothing to
    compare or the fight cannot be played on: an erupting Waterfall Giant takes no damage, which Fight does not know."""
    if any(giant.ERUPTING in e.statuses for e in c.enemies):
        return options
    end = time.time() + LIMIT
    plans = choices(c, options)
    if len(plans) < 2 or not any(e.hp > 0 for e in c.enemies):
        return options
    cost, deaths, n = [0.0] * len(plans), [0] * len(plans), 0
    for k in range(SAMPLES):
        if k and time.time() > end:
            break
        start = from_screen(c, deck, states, names, random.Random(seed * 1000 + k))
        if start is None:
            return options
        # the same draws for every plan, so that they differ by the plan and not by luck
        tries = []
        for p in plans:
            tries.append(play_on(start, p, random.Random(seed * 1000 + k), end if k else None))
            if tries[-1] is None:
                break
        if tries[-1] is None:  # out of time: a round that not every plan has played counts for none of them
            break
        for i, (x, dead) in enumerate(tries):
            cost[i] += x
            deaths[i] += dead
        n += 1
    order = sorted(range(len(plans)), key=lambda i: cost[i] / n - (POWER_FIRST if power_first(c, plans[i], plans) else 0))
    out = []
    for i in order:
        p = plans[i]
        more = (cost[i] - cost[order[0]]) / n
        p.ahead = ("costs least over the next turns" if i == order[0] else f"about {more:.0f} HP worse over the next turns"
                   if more >= 1 else "about as good over the next turns") + (
                       f", died in {deaths[i]} of {n} tries" if deaths[i] else "")
        p.behind, p.lead, p.tries = round(more, 1), None, n
        out.append(p)
    out[0].lead = min(p.behind for p in out[1:])
    end_now = [p for p in options if not p.actions and all(p is not q for q in out)]
    return out + end_now
