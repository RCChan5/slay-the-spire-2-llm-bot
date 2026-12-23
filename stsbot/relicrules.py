"""The relics that change a fight, in numbers, for the planner (this turn) and lookahead.py (the turns after it).

    rules(names) -> Rules: what these relics do together
    after_card(...) and at_end(...) -> Gain: what they give for a card played and at the end of the turn

Only relics that act during a turn or on later turns are here. What a relic gives at the start of the fight (Anchor's
block, Vajra's Strength) is on the screen by the time the bot plans. Doubled block (Pael's Legion, Vambrace) is in
turnwatch.py. Left to the LLM, which reads every relic's
text: relics that count over several fights (Pen Nib, Nunchaku, Tuning Fork, Iron Club), those that do something random
with cards (Mummified Hand, Crossbow, Toolbox), and Pendulum, which did not help in simulated fights.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from functools import lru_cache


@dataclass(frozen=True)
class Rules:
    # per card played
    third_attack: tuple = ()  # every 3rd Attack in a turn: some of "strength", "dexterity", "block", "one"
    third_skill: int = 0  # every 3rd Skill in a turn: damage to all
    attack_block: int = 0  # block for each Attack
    dear_block: int = 0  # block for each card that costs 2 or more
    power_block: int = 0  # block for the first Power of the fight
    power_all: int = 0  # damage to all for each Power
    power_draw: int = 0
    exhaust_all: int = 0  # damage to all for each card exhausted
    exhaust_one: int = 0
    vulnerable: float = 0.0  # extra damage on Vulnerable, above 1.5
    boot: int = 0  # attack damage below this counts as this
    most_cards: int = 0  # cards that can be played in a turn (0: any number)
    kill_energy: int = 0  # energy and a card for each enemy that dies
    x_more: int = 0  # a card with cost X counts so much more energy
    potion_strength: int = 0  # Strength this turn for a potion used
    first_loss_free: bool = False  # the first HP lost on the player's turn come back
    less_loss: int = 0  # each loss of HP is so much smaller
    # at the end of the turn
    bare_block: int = 0  # block if there is none
    hand_block: int = 0  # block for each card left in hand
    calm_block: int = 0  # block if no Attack was played
    shield_one: int = 0  # damage to one if there is 10 block or more
    empty_all: int = 0  # damage to all if the hand is empty
    seventh_all: int = 0  # damage to all at the end of turn 7
    most_loss: int = 0  # HP that can be lost in a turn (0: any number)
    # at the start of a later turn
    turn_energy: tuple = ()  # (turn, energy)
    turn_block: tuple = ()  # (turn, block)
    turn_strength: tuple = ()  # (turn, Strength and Dexterity)
    late_energy: int = 0  # energy on turn 3 and every turn after it
    each_block: int = 0
    each_all: int = 0  # damage to all
    each_turn_all: int = 0  # the same, times the number of the turn
    each_strength: int = 0
    each_foe_strength: int = 0
    each_draw: int = 0
    early_draw: int = 0  # cards more on turns 1 to 3
    third_energy: int = 0  # energy every so many turns (3: every 3rd)
    fourth_draw: int = 0  # cards more every 4th turn
    calm_energy: int = 0  # energy after a turn without an Attack
    spare_energy: int = 0  # energy after a turn that ended with some left
    keeps_energy: bool = False
    keeps_block: int = 0  # block that stays
    keeps_turn: int = 0  # at the start of this turn all block stays
    keeps_hand: bool = False
    keeps_first: bool = False  # the hand stays at the end of the first turn
    few_draw: int = 0  # cards more after a turn with 3 cards or fewer
    no_draw: bool = False  # cards cannot draw
    shuffle_block: int = 0
    hurt_block: int = 0  # block next turn after losing HP
    hurt_draw: int = 0  # cards drawn the first time HP is lost
    strike_damage: int = 0  # more damage for cards with "Strike" in the name
    upgraded_damage: int = 0  # more damage for upgraded Attacks


RELICS = {
    "Kunai": {"third_attack": ("dexterity",)}, "Shuriken": {"third_attack": ("strength",)},
    "Kusarigama": {"third_attack": ("one",)}, "Ornamental Fan": {"third_attack": ("block",)},
    "Letter Opener": {"third_skill": 5}, "Daughter of the Wind": {"attack_block": 1},
    "Intimidating Helmet": {"dear_block": 4}, "Permafrost": {"power_block": 7}, "Lost Wisp": {"power_all": 8},
    "Game Piece": {"power_draw": 1}, "Charon's Ashes": {"exhaust_all": 3}, "Forgotten Soul": {"exhaust_one": 1},
    "Paper Phrog": {"vulnerable": 0.25}, "The Boot": {"boot": 5}, "Velvet Choker": {"most_cards": 6},
    "Orichalcum": {"bare_block": 6}, "Orichalcum???": {"bare_block": 3}, "Cloak Clasp": {"hand_block": 1},
    "Ripple Basin": {"calm_block": 4}, "Parrying Shield": {"shield_one": 6}, "Screaming Flagon": {"empty_all": 20},
    "Stone Calendar": {"seventh_all": 52}, "Diamond Diadem": {"keeps_turn": 2}, "Beating Remnant": {"most_loss": 20},
    "Candelabra": {"turn_energy": ((2, 2),)}, "Chandelier": {"turn_energy": ((3, 3),)},
    "Horn Cleat": {"turn_block": ((2, 14),)}, "Captain's Wheel": {"turn_block": ((3, 18),)},
    "Sparkling Rouge": {"turn_strength": ((3, 1),)}, "Pael's Flesh": {"late_energy": 1}, "Sai": {"each_block": 7},
    "Mercury Hourglass": {"each_all": 3}, "Mr. Struggles": {"each_turn_all": 1},
    "Brimstone": {"each_strength": 2, "each_foe_strength": 1}, "Toasty Mittens": {"each_strength": 1},
    "Pael's Blood": {"each_draw": 1}, "Snecko Eye": {"each_draw": 2}, "Fiddle": {"each_draw": 2, "no_draw": True},
    "Ring of the Drake": {"early_draw": 2}, "Happy Flower": {"third_energy": 3}, "Happy Flower???": {"third_energy": 5},
    "Pollinous Core": {"fourth_draw": 2}, "Art of War": {"calm_energy": 1}, "Pael's Tears": {"spare_energy": 2},
    "Ice Cream": {"keeps_energy": True}, "Sturdy Clamp": {"keeps_block": 10}, "Runic Pyramid": {"keeps_hand": True}, "Ringing Triangle": {"keeps_first": True},
    "Pocketwatch": {"few_draw": 3}, "The Abacus": {"shuffle_block": 6},
    "Self-Forming Clay": {"hurt_block": 3}, "Centennial Puzzle": {"hurt_draw": 3},
    "Strike Dummy": {"strike_damage": 3}, "Strike Dummy???": {"strike_damage": 1},
    "Miniature Cannon": {"upgraded_damage": 3}, "Gremlin Horn": {"kill_energy": 1}, "Chemical X": {"x_more": 2},
    "Reptile Trinket": {"potion_strength": 3}, "Demon Tongue": {"first_loss_free": True}, "Tungsten Rod": {"less_loss": 1},
}
NONE = Rules()
FAN_BLOCK, KUSARIGAMA = 4, 6


@dataclass
class Gain:
    block: int = 0
    strength: int = 0
    dexterity: int = 0
    all: int = 0  # damage to every enemy
    one: list = field(default_factory=list)  # damage to an enemy at random, one entry each
    draw: int = 0
    energy: int = 0


def rules(names: list[str]) -> Rules:
    return _rules(tuple(sorted(n for n in names if n in RELICS)))


@lru_cache(maxsize=64)
def _rules(names: tuple[str, ...]) -> Rules:
    out = {}
    for n in names:
        for k, v in RELICS[n].items():
            out[k] = v if k not in out or isinstance(v, bool) or k == "third_energy" else out[k] + v
    return Rules(**out) if out else NONE


def after_card(r: Rules, kind: str, cost: int, exhausted: int, attacks: int, skills: int, powers: int) -> Gain | None:
    """exhausted: how many cards it exhausts, itself too. attacks, skills: played this turn, with this card; powers: this fight. None: nothing happens."""
    if r is NONE:
        return None
    g = Gain()
    if kind == "Attack":
        g.block += r.attack_block
        if attacks % 3 == 0:
            for what in r.third_attack:
                if what == "one":
                    g.one.append(KUSARIGAMA)
                elif what == "block":
                    g.block += FAN_BLOCK
                else:
                    setattr(g, what, getattr(g, what) + 1)
    elif kind == "Skill" and skills % 3 == 0:
        g.all += r.third_skill
    elif kind == "Power":
        g.all += r.power_all
        g.draw += r.power_draw
        g.block += r.power_block if powers == 1 else 0
    if cost >= 2:
        g.block += r.dear_block
    g.all += r.exhaust_all * exhausted
    if r.exhaust_one:
        g.one += [r.exhaust_one] * exhausted
    return g


def at_end(r: Rules, block: int, left: int, attacks: int, turn: int) -> Gain | None:
    """left: the cards still in hand."""
    if r is NONE:
        return None
    g = Gain()
    g.block = r.hand_block * left + (r.calm_block if not attacks else 0)
    if not block:
        g.block += r.bare_block
    if r.shield_one and block + g.block >= 10:
        g.one.append(r.shield_one)
    g.all = (r.empty_all if not left else 0) + (r.seventh_all if turn == 7 else 0)
    return g


assert all(k in {f.name for f in fields(Rules)} for d in RELICS.values() for k in d)
