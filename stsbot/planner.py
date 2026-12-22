"""Choose this turn's plays by trying every order of playable cards and scoring the result.

The simulation is deliberately simple: damage (x1.5 on Vulnerable), block against the enemies' shown
intents (x0.75 when they are Weak), Strength added to later hits, and rough future values for debuffs,
powers and draws. Cards whose text was not understood are left out rather than guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .screen import Card, Combat

UPGRADE_HAND_VALUE = 1.5  # Armaments: a card in hand gets better for the rest of the fight
CLEAR_BAD_VALUE = 7.0  # discarding or exhausting a curse or status card: no more dead draws this fight
ENERGY_LEFT = 0.02  # tie-breaker only: far below a point of damage or HP
KILL_BONUS = 3.0  # a tie-breaker: a kill counts mainly through the damage that enemy no longer deals
HP_LOSS_WEIGHT = 10.0  # user rule: block first at any HP; HP lost outweighs damage dealt
VULN_VALUE = 2.0  # per stack per living enemy (extra damage on later turns)
WEAK_VALUE = 1.5
POWER_VALUE = 7.0
STRENGTH_VALUE = 3.0
DRAW_VALUE = 1.5


@dataclass(frozen=True)
class Action:
    card: int  # index into the hand as read
    target: int | None  # enemy index, or None


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    score: float = 0.0
    why: str = ""
    ahead: str = ""  # how it compares over the next turns (lookahead.py)
    block_after: int = 0  # block once the plan is played (for the potion emergency check)


@dataclass
class _Foe:
    hp: int
    incoming: int
    vuln: int = 0
    weak: int = 0  # applied this turn only: the shown intent already counts Weak it had before
    block: int = 0
    slippery: int = 0  # Slippery: each of the next N hits deals only 1 damage
    shell: int | None = None  # Hardened Shell: how much HP it can still lose this turn (None: no such power)
    ghost: bool = False  # Intangible: every hit this turn deals 1
    cap: int = 0  # Hard to Kill: no hit takes more HP than this (0: no such power)


def _score(foes: list[_Foe], start: list[_Foe], block: int, strength: int, powers: int, draws: int,
           self_damage: int = 0, hp_loss: int = 0, power_value: float = 7.0,
           hp_weight: float = HP_LOSS_WEIGHT) -> tuple[float, str]:
    dealt = sum(max(0, s.hp - f.hp) for s, f in zip(start, foes))
    kills = sum(1 for s, f in zip(start, foes) if s.hp > 0 and f.hp <= 0)
    incoming = sum(int(f.incoming * (0.75 if f.weak else 1.0)) for f in foes if f.hp > 0)
    incoming += self_damage  # status cards in hand that hurt at the end of the turn (Infection, Burn)
    loss = max(0, incoming - block) + hp_loss  # hp_loss: Beckon and the like, which block does not stop
    alive = [f for f in foes if f.hp > 0]
    debuffs = sum(min(f.vuln, 3) * VULN_VALUE + min(f.weak, 3) * WEAK_VALUE for f in alive)
    if not alive:
        loss = 0  # the fight ends before they act
        debuffs = 0
    s = dealt + kills * KILL_BONUS - loss * hp_weight + debuffs + powers * power_value \
        + strength * STRENGTH_VALUE + draws * DRAW_VALUE
    why = f"deal {dealt}, kill {kills}, take {loss} of {incoming}"
    return s, why


def plan_turn(c: Combat, options: list | None = None, hp_weight: float = HP_LOSS_WEIGHT,
              power_weight: float = 1.0) -> Plan:
    """The best plan. power_weight: how much more than usual a Power is worth. If options is a list, it is filled with the best plan for each different first
    play (for the LLM to choose from), best first."""
    from .giant import ERUPTING
    start = [_Foe(e.hp, e.incoming, e.statuses.get("Vulnerable", 0), 0, e.block, e.statuses.get("Slippery", 0),
                  0 if ERUPTING in e.statuses else e.statuses.get("Hardened Shell"), "Intangible" in e.statuses,
                  e.statuses.get("Hard to Kill", 0))
             for e in c.enemies]
    from .handpick import BAD_CARDS
    bad_in_hand = sum(1 for card in c.hand if card.name.rstrip("+") in BAD_CARDS
                      or (card.effects and card.effects.unplayable))
    hand = c.hand
    # Cards that hurt at the end of the turn while still in hand (Burn: damage; Beckon: lost HP, which block
    # does not stop). Playing one, where it can be played, takes it out of the hand.
    hurt = [card.effects.end_hurt if card.effects else 0 for card in hand]
    loss = [(card.effects.end_loss if card.effects else 0) for card in hand]
    per_card = [(card.effects.loss_per_card if card.effects else 0) for card in hand]

    def pain(used) -> tuple[int, int]:
        left = [i for i in range(len(hand)) if i not in used]
        return (sum(hurt[i] for i in left),
                sum(loss[i] for i in left) + sum(per_card[i] for i in left) * len(left))

    # A Power pays off over the turns left: worth more early in a fight than near its end.
    power_value = POWER_VALUE * power_weight * (1.4 if c.turn <= 2 else 1.0 if c.turn <= 4 else 0.7)
    if sum(e.hp for e in c.enemies if e.hp > 0) <= 20:
        power_value *= 0.4  # the fight is nearly over
    self_damage, hp_loss = pain(frozenset())
    by_first: dict = {}
    score, why = _score(start, start, c.block, 0, 0, 0, self_damage, hp_loss, power_value, hp_weight)
    best = Plan(score=score, why=why, block_after=c.block)
    seen: set = set()

    def go(used: frozenset, energy: int, foes: list[_Foe], block: int, strength: int, powers: int, draws: int,
           actions: list[Action]):
        nonlocal best
        key = (tuple(sorted(hand[i].name for i in used)), energy,
               tuple((f.hp, f.vuln, f.weak, f.block, f.slippery) for f in foes),
               block, strength)
        if key in seen:
            return
        seen.add(key)
        sd, hl = pain(used)
        s, why = _score(foes, start, block, strength, powers, draws, sd, hl, power_value, hp_weight)
        s += ENERGY_LEFT * energy  # equal outcome for less energy: the most efficient block (user rule)
        played = [hand[i].effects for i in used if hand[i].effects]
        s += UPGRADE_HAND_VALUE * sum(1 for e in played if e.upgrades_hand)
        own = sum(e.self_loss for e in played)
        if own:  # HP paid for the cards themselves: gone even if the fight ends now
            s -= hp_weight * own
            why += f", pay {own} HP"
        s += CLEAR_BAD_VALUE * min(bad_in_hand, sum(e.clears_hand for e in played))
        if s > best.score + 1e-9:
            best = Plan(list(actions), s, why, block_after=block)
        if options is not None and actions:
            first = (hand[actions[0].card].name, actions[0].target)
            if first not in by_first or s > by_first[first].score:
                by_first[first] = Plan(list(actions), s, why, block_after=block)
        if all(f.hp <= 0 for f in foes):
            return
        tried: set = set()
        for i, card in enumerate(hand):
            e = card.effects
            removes_pain = (hurt[i] or loss[i] or per_card[i]) and card.cost is not None
            if i in used or e is None or (e.unplayable and not removes_pain) or not (e.known or removes_pain):
                continue
            if e.condition and re.search(r"every card in your Hand is an Attack", e.condition, re.I):
                others = [hand[j] for j in range(len(hand)) if j != i and j not in used]
                if any((o.effects.kind if o.effects else "") != "Attack" for o in others):
                    continue  # Clash: only playable with nothing but Attacks in hand
            if e.self_loss and e.self_loss + sum(hand[j].effects.self_loss for j in used if hand[j].effects) >= c.hp:
                continue  # it would kill the player
            cost = card.cost if card.cost is not None else 99
            if e.cheaper:  # the cost read already counts the Attacks played before this plan
                cost = max(0, cost - e.cheaper * sum(1 for j in used if hand[j].effects and hand[j].effects.kind == "Attack"))
            hits = e.hits
            gone = [hand[j].effects for j in used if hand[j].effects and hand[j].effects.kind != "Potion"]
            less = len(gone) if c.tender and e.kind != "Potion" else 0  # Tender: 1 less for each card before it
            gain = max(0, e.block - less) if e.block else 0
            if c.double_in == 0 and e.kind != "Potion" and not any(g.block for g in gone):
                gain *= 2  # only the first block card is doubled
            if card.x_cost:  # X: all the energy left, once per energy
                if energy < 1:
                    continue
                cost, hits = energy, max(1, e.hits) * energy
            if cost > energy:
                continue
            targets = [j for j, f in enumerate(foes) if f.hp > 0] if e.needs_target else [None]
            for t in targets:
                sig = (card.name, t)
                if sig in tried:
                    continue  # two copies of a card at one target lead to the same states
                tried.add(sig)
                nf = [_Foe(f.hp, f.incoming, f.vuln, f.weak, f.block, f.slippery, f.shell, f.ghost,
                           f.cap) for f in foes]
                hit_targets = [j for j, f in enumerate(nf) if f.hp > 0] if e.all_enemies else ([t] if t is not None else [])
                if e.damage:
                    for j in hit_targets:
                        potion = e.kind == "Potion"  # Strength and Vulnerable do not change a potion's damage
                        per = e.damage if potion else max(0, e.damage + strength - less)
                        if nf[j].vuln and not potion:
                            per = int(per * 1.5)
                        for _ in range(hits):
                            hit = per
                            if nf[j].slippery > 0:  # Slippery: this hit deals 1 and uses a stack
                                hit = 1
                                nf[j].slippery -= 1
                            if nf[j].ghost:
                                hit = min(hit, 1)
                            soak = min(nf[j].block, hit)
                            nf[j].block -= soak
                            lost = min(hit - soak, nf[j].cap) if nf[j].cap else hit - soak
                            if nf[j].shell is not None:
                                lost = min(lost, nf[j].shell)
                                nf[j].shell -= lost
                            nf[j].hp -= lost
                for j in hit_targets:
                    nf[j].vuln += e.vulnerable
                    nf[j].weak += e.weak
                go(used | {i}, energy - cost + e.energy, nf, block + gain, strength + e.strength,
                   powers + (1 if e.kind == "Power" else 0), draws + e.draw, actions + [Action(i, t)])

    go(frozenset(), c.energy, start, c.block, 0, 0, 0, [])
    if options is not None:
        options.extend(sorted(by_first.values(), key=lambda p: -p.score))
        options.append(Plan([], _score(start, start, c.block, 0, 0, 0, self_damage, hp_loss, power_value, hp_weight)[0],
                            "end turn now", block_after=c.block))
    return best


def plan_with(c: Combat, name: str, effects) -> tuple[Combat, Plan]:
    """The best plan if a potion may be used too: it plays like a card that costs nothing."""
    c2 = replace(c, hand=c.hand + [Card(name, 0, 0.0, 0.0, effects)])
    return c2, plan_turn(c2)


def hp_cost(p: Plan) -> int:
    """The HP the plan's turn costs (kills and Weak counted)."""
    m = re.search(r"take (\d+) of", p.why)
    return int(m.group(1)) if m else 0


def describe(c: Combat, p: Plan) -> str:
    if not p.actions:
        return f"End turn ({p.why})"
    steps = []
    for a in p.actions:
        name = c.hand[a.card].name
        steps.append(name if a.target is None else f"{name} -> enemy {a.target + 1}")
    return " , ".join(steps) + f", end turn ({p.why})"
