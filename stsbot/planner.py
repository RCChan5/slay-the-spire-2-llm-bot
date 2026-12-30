"""Choose this turn's plays by trying every order of playable cards and scoring the result.

The simulation is deliberately simple: damage (x1.5 on Vulnerable), block against the enemies' shown
intents (x0.75 when they are Weak), Strength added to later hits, and rough future values for debuffs,
powers and draws. Cards whose text was not understood are left out rather than guessed at.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .lasting import BURNING, TURN, exhausts_picked, in_play, powers_of
from .relicrules import NONE, Gain, after_card, at_end
from .screen import Card, Combat

UPGRADE_HAND_VALUE = 1.5  # Armaments: a card in hand gets better for the rest of the fight
CLEAR_BAD_VALUE = 7.0  # discarding or exhausting a curse or status card: no more dead draws this fight
ENERGY_AHEAD = 8.0  # what an energy counts when the states worth playing on are chosen
ENERGY_LEFT = 0.02  # tie-breaker only: far below a point of damage or HP
KILL_BONUS = 3.0  # a tie-breaker: a kill counts mainly through the damage that enemy no longer deals
HP_LOSS_WEIGHT = 10.0  # user rule: block first at any HP; HP lost outweighs damage dealt
VULN_VALUE = 2.0  # per stack per living enemy (extra damage on later turns)
WEAK_VALUE = 1.5
POWER_VALUE = 7.0
STRENGTH_VALUE = 3.0
DRAW_VALUE = 1.5
KEPT_BLOCK = 0.8  # Barricade: a point of block that is still there next turn
MOST_KEPT = 80
BEHIND = 1.5  # Back Attack: an enemy behind the player hits this much harder
WITHER_EVERY = 6  # Withering Presence: so many cards bring a Wither
WITHER_STEP = 3  # so much more a Wither hurts each time its boss grows stronger (3, 6, 9 in run 16)
ENRAGE_COST = 2.0  # what a Strength gained for the rest of the fight counts (Enrage)
CRAB_RAGE = 6, 99  # Strength and block that one of the two crabs gains when the other dies
# The Insatiable: what it counts (as score) when so many turns are left before the player is eaten, once this turn is over
PIT_COST = {0: 5000.0, 1: 150.0, 2: 40.0, 3: 10.0}
# A full hand with much energy against three enemies has millions of orders: planning one took minutes. After each card only
# so many of the most promising states are played on. A usual turn has fewer, so every order of it is still tried.
WIDTH = 250
BOMB_WAIT = 14  # the damage a usual turn does until The Bomb goes off
BOMB_VALUE = 0.4  # for each point of damage of The Bomb, as far as the enemies have the HP for it in three turns
HEAL_VALUE = 6.0  # an HP healed: less than one not lost, as it can wait for a quiet turn
HOLLOW_BONUS = 6.0  # a fully blocked attack of an Imbalanced enemy: it is stunned next turn
FED_COST = 10.0  # a Corpse Slug that has eaten a dead one keeps the Strength
WAKE_COST = 15.0  # for each quiet turn that is lost by waking an enemy (Asleep: it wakes when it loses HP)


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
    behind: float | None = None  # HP it costs more than the first plan over the next turns (lookahead.py; None: not compared)
    lead: float | None = None  # only of the first plan: HP the next best one costs more
    tries: int = 0  # how often the next turns were played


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
    thorns: int = 0  # damage to the player for every hit of an Attack
    spark: int = 0  # Vital Spark: every Skill played makes each enemy hit this turn deal so much more
    hits: int = 1  # of its attack
    asleep: int = 0  # Asleep: turns until it wakes by itself
    skittish: int = 0  # Skittish: block it gains after the first card that hits it in a turn (0: none, or it has it already)
    back: int = 0  # Reattach: killed, it comes back with this HP while another part lives
    stun: int = 0  # Plow, Shriek: at this HP it is stunned and does not attack this turn
    minion: bool = False  # it leaves when no enemy but minions is left
    crab: bool = False  # Crab Rage: gains Strength and block when the other one dies
    slow: bool = False  # Slow: each card played this turn makes later attacks hit it 10% harder
    brood: int = 0  # Infested: so many new enemies come out when it dies
    flank: bool = False  # Back Attack: hits harder while the player looks the other way
    artifact: int = 0  # so many more debuffs do nothing
    enrage: int = 0  # Enrage: Strength it gains for each Skill
    lives: int = 0  # Adaptable: so many times more it comes back, stronger; not before the next turn
    anger: int = 0  # Strength gained from this plan's Skills
    behind: bool | None = None  # it does so now (None: not known which way the player looks)
    half: bool = False  # Flutter, Soar: Attacks deal half damage to it
    flutter: int = 0  # Flutter: so many more hits of Attacks stun it and end that
    burrowed: bool = False  # it is stunned once all its block is gone
    unreal: bool = False  # Illusion: killed, it is back next turn
    ravenous: int = 0  # it eats an enemy that dies: stunned for a turn, but so much more Strength
    galvanic: int = 0  # each Power played costs the player so much damage
    binds: int = 0  # Constrict: the damage at the end of each turn, while it lives
    imbalanced: bool = False  # it is stunned next turn if its attack is fully blocked

    def take(self, hit: int, boot: int = 0) -> None:
        """One hit. boot: attack damage that gets through counts as at least this (The Boot)."""
        if self.slippery > 0:  # Slippery: this hit deals 1 and uses a stack
            hit = 1
            self.slippery -= 1
        if self.ghost:
            hit = min(hit, 1)
        soak = min(self.block, hit)
        self.block -= soak
        if self.burrowed and soak and not self.block:
            self.burrowed, self.incoming = False, 0
        lost = hit - soak
        if 0 < lost < boot and not self.ghost:
            lost = boot
        lost = min(lost, self.cap) if self.cap else lost
        if self.shell is not None:
            lost = min(lost, self.shell)
            self.shell -= lost
        self.hp -= lost
        if self.stun and self.hp <= self.stun:
            self.stun = self.incoming = 0


def _present(foes: list[_Foe]) -> list[_Foe]:
    """The enemies still in the fight: minions leave once all others are dead."""
    alive = [f for f in foes if f.hp > 0]
    return [] if any(not f.minion for f in foes) and all(f.minion for f in alive) else alive


def _enrage(foes: list[_Foe], before: list[_Foe]) -> None:
    """Crab Rage, once a card and the relics have acted."""
    if any(f.crab and f.hp <= 0 < b.hp for f, b in zip(foes, before)):
        for f in foes:
            if f.crab and f.hp > 0:
                f.block += CRAB_RAGE[1]
                f.incoming += CRAB_RAGE[0] * f.hits if f.incoming else 0


def _feast(foes: list[_Foe], before: list[_Foe]) -> None:
    """Ravenous: a Corpse Slug eats an enemy that died, and does nothing this turn."""
    n = sum(f.hp <= 0 < b.hp for f, b in zip(foes, before))
    for f in foes if n else ():
        if f.ravenous and f.hp > 0:
            f.incoming, f.anger = 0, f.anger + f.ravenous * n


def _debuff(f: _Foe, n: int) -> int:
    """How much of a debuff sticks: Artifact swallows it whole."""
    if n and f.artifact:
        f.artifact -= 1
        return 0
    return n


def _face(foes: list[_Foe], target: int | None) -> None:
    """The player turns to the enemy a card is aimed at, or to the last one that hits from behind. What the enemies are
    going to do was read before that."""
    pair = [f for f in foes if f.flank and f.hp > 0]
    front = pair[0] if len(pair) == 1 else foes[target] if target is not None and foes[target].flank else None
    for f in pair if front is not None else ():
        if f.behind is None:  # either way is as likely, so what is read is right or off by the 50%
            f.incoming = round(f.incoming * ((1 + 1 / BEHIND) / 2 if f is front else (1 + BEHIND) / 2))
        elif f is front and f.behind:
            f.incoming = round(f.incoming / BEHIND)
        elif f is not front and not f.behind:
            f.incoming = int(f.incoming * BEHIND)
        f.behind = f is not front


def _force(energy: int, foes: list[_Foe], strength: int) -> float:
    """How far a state is on the way to a kill: the damage done, and what makes the next Attacks bigger."""
    return ENERGY_AHEAD * (energy + 0.5 * strength + 0.5 * sum(f.vuln > 0 for f in foes if f.hp > 0)) - sum(
        max(0, f.hp) + min(f.block, 20) for f in foes) - 0.5 * min((f.hp for f in foes if f.hp > 0), default=0)


def _is_attack(card: Card) -> bool:
    return bool(card.effects) and card.effects.kind == "Attack"


def _relic_hits(foes: list[_Foe], gain: Gain) -> None:
    """Damage from relics. A random target is taken to be the enemy with the most HP: no kill is counted on."""
    for f in foes:
        if gain.all and f.hp > 0:
            f.take(gain.all)
    for d in gain.one:
        alive = [f for f in foes if f.hp > 0]
        if alive:
            max(alive, key=lambda f: f.hp).take(d)


def _score(foes: list[_Foe], start: list[_Foe], block: int, strength: int, powers: int, draws: int,
           self_damage: int = 0, hp_loss: int = 0, power_value: float = 7.0,
           hp_weight: float = HP_LOSS_WEIGHT, most_loss: int = 0, taint: int = 0,
           revive_cost: float = 0.0, sheltered: bool = False, reflect: int = 0, less_loss: int = 0) -> tuple[float, str]:
    dealt = sum(max(0, s.hp - f.hp) for s, f in zip(start, foes) if not s.unreal)
    kills = sum(1 for s, f in zip(start, foes) if s.hp > 0 and f.hp <= 0 and not s.unreal)
    blows = [(int((f.incoming + taint * f.hits) * (0.75 if f.weak else 1.0) * (0.5 if sheltered and f.vuln else 1.0)), f.hits)
             for f in _present(foes) if f.incoming]
    incoming = sum(n for n, _ in blows)
    if reflect:  # what the attackers take back, half as good as damage dealt before they hit
        dealt += sum(min(f.hp, reflect * f.hits) for f in _present(foes) if f.incoming) // 2
    incoming += self_damage  # status cards in hand that hurt at the end of the turn (Infection, Burn)
    loss = max(0, incoming - block) + hp_loss  # hp_loss: Beckon and the like, which block does not stop
    if less_loss and loss > hp_loss:  # Tungsten Rod: 1 less for each hit that gets through
        each = [n // max(1, h) for n, h in blows for _ in range(h)]
        left = block
        for n in each:
            loss -= min(n, less_loss) if n > left else 0
            left = max(0, left - n)
        loss = max(0, loss)
    if most_loss:  # Beating Remnant
        loss = min(loss, most_loss)
    alive = _present(foes)
    debuffs = sum(min(f.vuln, 3) * VULN_VALUE + min(f.weak, 3) * WEAK_VALUE for f in alive)
    woken = sum(s.asleep - 1 for s, f in zip(start, foes) if s.asleep > 1 and 0 < f.hp < s.hp)
    if not alive and not any(f.brood or f.lives for f in foes):
        loss = 0  # the fight ends before they act
    again = sum(1 for s, f in zip(start, foes) if f.back and s.hp > 0 >= f.hp) if any(f.back for f in alive) else 0
    s = dealt + kills * KILL_BONUS - again * revive_cost - loss * hp_weight + debuffs + powers * power_value \
        + strength * STRENGTH_VALUE + draws * DRAW_VALUE \
        - woken * WAKE_COST
    why = f"deal {dealt}, kill {kills}, take {loss} of {incoming}" + (", WAKES a sleeping enemy" if woken else "")
    return s, why


def _random_last(c: Combat, actions: list[Action]) -> list[Action]:
    """The same plays, with cards that exhaust a card at random (True Grit) moved behind plain ones: played first, they
    can take a card the plan still needs (2026-12-29: True Grit exhausted the Defend that was to follow)."""
    if c.tender or c.unmovable or c.double_in == 0 or any(c.hand[a.card].name.startswith("Unmovable") for a in actions):
        return actions  # there the order changes how much block comes

    def plain(a: Action) -> bool:
        card, e = c.hand[a.card], c.hand[a.card].effects
        return not (card.x_cost or e.exhausts_hand or e.needs_ashes or e.spent_block or e.spent_energy or e.slam
                    or e.doubles_block or e.next_twice or e.attack_energy or exhausts_picked(e)
                    or e.kind == "Attack" and any(f.statuses.get("Thorns") for f in c.enemies))

    out = list(actions)
    for a in reversed(actions):
        e = c.hand[a.card].effects
        if e.kind != "Skill" or not exhausts_picked(e) or not re.search(r"at random|random card", e.text, re.I):
            continue
        i = out.index(a)
        j = i
        while j + 1 < len(out) and plain(out[j + 1]):
            j += 1
        out.insert(j, out.pop(i))
    return out


def plan_turn(c: Combat, options: list | None = None, hp_weight: float = HP_LOSS_WEIGHT,
              power_weight: float = 1.0, revive_cost: float = 0.0) -> Plan:
    """The best plan. power_weight: how much more than usual a Power is worth. revive_cost: what killing a part that comes
    back (Reattach) counts against it while another one lives. If options is a list, it is filled with the best plan for each different first
    play (for the LLM to choose from), best first."""
    from .giant import ERUPTING
    start = [_Foe(e.hp, e.incoming, e.statuses.get("Vulnerable", 0), 0, e.block, e.statuses.get("Slippery", 0),
                  0 if ERUPTING in e.statuses else e.statuses.get("Hardened Shell"), "Intangible" in e.statuses,
                  e.statuses.get("Hard to Kill", 0), e.statuses.get("Thorns", 0), e.statuses.get("Vital Spark", 0),
                  e.intent_hits, e.statuses.get("Asleep", 0), e.statuses.get("Skittish", 0) + e.statuses.get("Curl Up", 0),
                  e.statuses.get("Reattach", 0), e.statuses.get("Plow", 0) or e.statuses.get("Shriek", 0),
                  "Minion" in e.statuses or "Illusion" in e.statuses, "Crab Rage" in e.statuses, "Slow" in e.statuses,
                  e.statuses.get("Infested", 0) + 2 * e.statuses.get("Surprise", 0) + e.statuses.get("Stock", 0),
                  "Back Attack" in e.statuses, e.statuses.get("Artifact", 0), e.statuses.get("Enrage", 0),
                  e.statuses.get("Adaptable", 0), 0, None if c.facing is None else j != c.facing,
                  "Flutter" in e.statuses or "Soar" in e.statuses, e.statuses.get("Flutter", 0), "Burrowed" in e.statuses,
                  "Illusion" in e.statuses, e.statuses.get("Ravenous", 0), e.statuses.get("Galvanic", 0),
                  c.statuses.get("Constrict", 0) if "Constricts" in e.statuses else 0, "Imbalanced" in e.statuses)
             for j, e in enumerate(c.enemies)]
    from .handpick import BAD_CARDS
    bad = [card.name.rstrip("+") in BAD_CARDS or bool(card.effects and card.effects.unplayable) for card in c.hand]
    bad_in_hand = sum(bad)
    hand = c.hand
    # Cards that hurt at the end of the turn while still in hand (Burn: damage; Beckon: lost HP, which block
    # does not stop). Playing one, where it can be played, takes it out of the hand.
    hurt = [card.effects.end_hurt if card.effects else 0 for card in hand]
    loss = [(card.effects.end_loss if card.effects else 0) for card in hand]
    per_card = [(card.effects.loss_per_card if card.effects else 0) for card in hand]

    def pain(used) -> tuple[int, int]:
        left = [i for i in range(len(hand)) if i not in used]
        return (sum(hurt[i] for i in left) + c.statuses.get("Disintegration", 0),
                sum(loss[i] for i in left) + sum(per_card[i] for i in left) * len(left))

    # A Power pays off over the turns left: worth more early in a fight than near its end.
    power_value = POWER_VALUE * power_weight * (1.4 if c.turn <= 2 else 1.0 if c.turn <= 4 else 0.7)
    if sum(e.hp for e in c.enemies if e.hp > 0) <= 20 and not any(e.statuses.get("Adaptable") for e in c.enemies):
        power_value *= 0.4  # the fight is nearly over
    by_first: dict = {}
    sandpit = c.statuses.get("Sandpit", 0)
    barricade = "Barricade" in c.statuses or c.relics.keeps_turn == c.turn + 1  # Diamond Diadem keeps it once
    plays_left, skills_left = c.plays_left, c.skills_left
    enraged, paired, crabs = (any(p in e.statuses for e in c.enemies) for p in ("Enrage", "Back Attack", "Crab Rage"))
    any_bound = c.bound_used or any(h.bound for h in hand)
    once_more = any(e.statuses.get("Adaptable") for e in c.enemies)
    relics = c.relics
    chained = any(h.effects and (h.effects.next_free or h.effects.next_twice) for h in hand)  # the order of the Attacks matters
    hungry, zap = any("Ravenous" in e.statuses for e in c.enemies), any("Galvanic" in e.statuses for e in c.enemies)
    # Powers in play, and in hand, that change what other cards do this turn (Corruption, Feel No Pain, Cruelty, ...)
    ready = {k: n for k, n in in_play(c.statuses).items() if k in TURN}
    coming_powers = {i: got for i, h in enumerate(hand) if h.effects and h.effects.kind == "Power"
                     and (got := [(k, n) for k, n in powers_of(h.effects.text) if k in TURN])}

    def waiting(actions: list[Action]) -> tuple[bool, int]:
        """(the next Attack is free: Unrelenting, how many Attacks will be played twice: One-Two Punch)"""
        free, extra = False, 0
        for a in actions:
            g = hand[a.card].effects
            free = g.next_free if g.kind == "Attack" else free
            extra = extra + g.next_twice if g.kind != "Attack" else max(0, extra - 1)
        return free, extra

    def rate(foes: list[_Foe], used, out, block: int, strength: int, powers: int, draws: int,
             taint: int = 0) -> tuple[float, str, int]:
        """_score once the relics have acted at the end of the turn, and the block then."""
        sd, hl = pain(used | out)
        sd += max((f.binds for f in foes if f.hp > 0), default=0)
        sd += c.gas if c.gas and _present(foes) else 0
        if c.wither:
            n = sum(1 for i in used if hand[i].effects and hand[i].effects.kind != "Potion")
            sd += c.wither * ((c.withered + n) // WITHER_EVERY)
        on = [hand[i].effects for i in used if hand[i].effects]
        if relics is not NONE:
            cards = [hand[i].effects.kind for i in used if hand[i].effects and hand[i].effects.kind != "Potion"]
            end = at_end(relics, block, len(hand) - len(used | out), c.attacks + cards.count("Attack"), c.turn)
            block += end.block
            if end.all or end.one:
                foes = [replace(f) for f in foes]
                _relic_hits(foes, end)
        s, why = _score(foes, start, block, strength, powers, draws, sd, hl, power_value, hp_weight, relics.most_loss,
                        taint, revive_cost, c.sheltered or any(e.shelter for e in on), c.reflect + sum(e.reflect for e in on),
                        relics.less_loss)
        if bomb := sum(e.bomb for e in on):
            s += BOMB_VALUE * sum(min(bomb, max(0, f.hp - 3 * BOMB_WAIT)) for f in _present(foes))
        if heal := sum(e.heal for e in on):
            s += HEAL_VALUE * min(heal, c.max_hp - c.hp)
        if enraged:
            s -= ENRAGE_COST * sum(f.anger for f in foes if f.hp > 0)
        if hungry:
            s -= sum(FED_COST for f in foes if f.hp > 0 and f.anger)
        if any(f.imbalanced and f.incoming and f.hp > 0 for f in foes) and "take 0 of" in why:
            s += HOLLOW_BONUS
        if _present(foes) and (barricade or any(hand[i].name.startswith("Barricade") for i in used)):
            coming = sum(int(f.incoming * (0.75 if f.weak else 1)) for f in _present(foes))
            s += KEPT_BLOCK * min(max(0, block - coming), MOST_KEPT)
        if sandpit and _present(foes):
            left = sandpit - 1 + sum(hand[i].effects.escape for i in used if hand[i].effects)
            s -= PIT_COST.get(max(0, left), 0.0)
            why += ", EATEN by the Sandpit" if left <= 0 else ""
        return s, why, block

    score, why, after = rate(start, frozenset(), frozenset(), c.block, 0, 0, 0)
    best = Plan(score=score, why=why, block_after=after)
    seen: set = set()
    vigor = int(c.statuses.get("Vigor", 0) * (0.75 if c.statuses.get("Weak") else 1))

    def look(used: frozenset, out: frozenset, energy: int, foes: list[_Foe], block: int, strength: int, powers: int, draws: int,
             actions: list[Action], taint: int = 0, stung: int = 0, given: bool = False) -> float | None:
        """Rate a state: the cards played so far, then the turn ends. How promising it is to play on from it, None if
        there is no point. out: cards exhausted by others. taint: what Vital Spark added to each enemy hit. stung: HP
        lost to Thorns. given: a card of this plan gave block."""
        nonlocal best
        key = (tuple(sorted((hand[i].name, hand[i].bound) for i in used)), tuple(sorted(hand[i].name for i in out)), energy,
               tuple((f.hp, f.vuln, f.weak, f.block, f.slippery, f.skittish, f.incoming, f.artifact, f.flutter, f.burrowed) for f in foes),
               block, strength, taint, stung, given, waiting(actions) if chained else ())
        if key in seen:
            return None
        seen.add(key)
        s, why, after = rate(foes, used, out, block, strength, powers, draws, taint)
        s += ENERGY_LEFT * energy  # equal outcome for less energy: the most efficient block (user rule)
        played = [hand[i].effects for i in used if hand[i].effects]
        s += UPGRADE_HAND_VALUE * sum(1 for e in played if e.upgrades_hand)
        losses = [hand[a.card].effects.self_loss for a in actions if hand[a.card].effects.self_loss]
        own = sum(max(0, n - relics.less_loss) for n in losses[relics.first_loss_free and not c.hurt:]) + stung
        if own:  # HP paid for the cards themselves: gone even if the fight ends now
            s -= hp_weight * own
            why += f", pay {own} HP"
        s += CLEAR_BAD_VALUE * min(bad_in_hand, sum(e.clears_hand for e in played) + sum(bad[i] for i in out))
        if s > best.score + 1e-9:
            best = Plan(list(actions), s, why, block_after=after)
        if options is not None and actions:
            first = (hand[actions[0].card].name, actions[0].target)
            if first not in by_first or s > by_first[first].score:
                by_first[first] = Plan(list(actions), s, why, block_after=after)
        if not _present(foes) and not once_more:
            return None
        # Energy, cards that cost HP and Powers pay off with the cards after them
        return s + ENERGY_AHEAD * energy + hp_weight * own + STRENGTH_VALUE * strength

    def grow(kids: list[tuple], used: frozenset, out: frozenset, energy: int, foes: list[_Foe], block: int, strength: int,
             powers: int, draws: int, actions: list[Action], taint: int = 0, stung: int = 0, given: bool = False) -> None:
        """Add the states that one more card leads to."""
        played = [hand[i].effects for i in used if hand[i].effects]
        on = ready
        if coming_powers and any(i in used for i in coming_powers):
            on = dict(ready)
            for i in used:
                for k, n in coming_powers.get(i, ()):
                    on[k] = on.get(k, 0) + n
        corrupt = "corrupt" in on
        if not corrupt and any(k in on for k in BURNING):
            on = {k: n for k, n in on.items() if k not in BURNING}
        tied = any_bound and (c.bound_used or any(hand[i].bound for i in used))
        only_potions = sum(1 for e in played if e.kind != "Potion") >= plays_left
        no_skills = sum(e.kind == "Skill" for e in played) >= skills_left
        tried: set = set()
        for i, card in enumerate(hand):
            e = card.effects
            removes_pain = (hurt[i] or loss[i] or per_card[i]) and card.cost is not None
            if i in used or i in out or e is None or (e.unplayable and not removes_pain) or not (e.known or removes_pain):
                continue
            if card.bound and tied:
                continue
            if only_potions and e.kind != "Potion":
                continue
            if no_skills and e.kind == "Skill":
                continue
            if e.condition and re.search(r"every card in your Hand is an Attack", e.condition, re.I):
                others = [hand[j] for j in range(len(hand)) if j != i and j not in used and j not in out]
                if any((o.effects.kind if o.effects else "") != "Attack" for o in others):
                    continue  # Clash: only playable with nothing but Attacks in hand
            if e.self_loss and e.self_loss + stung + sum(hand[j].effects.self_loss for j in used if hand[j].effects) >= c.hp:
                continue  # it would kill the player
            cost = card.cost if card.cost is not None else 99
            if e.cheaper:  # the cost read already counts the Attacks played before this plan
                cost = max(0, cost - e.cheaper * sum(hand[j].effects.plays for j in used if hand[j].effects and hand[j].effects.kind == "Attack"))
            if e.kind == "Attack" and chained:
                free, extra = waiting(actions)
                cost = 0 if free and not card.x_cost else cost
                e = replace(e, replay=e.replay + 1) if extra else e
            if corrupt and e.kind == "Skill" and card.cost is not None:
                cost = 0
            if e.slam:  # its number is not on the card: the block at that moment, Strength and Weak as for other Attacks
                e = replace(e, damage=int(max(0, block + c.statuses.get("Strength", 0)) * (0.75 if c.statuses.get("Weak") else 1)))
            hits = e.hits
            if vigor and e.kind == "Attack" and e.damage and any(hand[j].effects and hand[j].effects.kind == "Attack" for j in used):
                e = replace(e, damage=max(0, e.damage - vigor))  # every Attack shows it, the first one uses it up
            gone = [hand[j].effects for j in used if hand[j].effects and hand[j].effects.kind != "Potion"]
            less = len(gone) if c.tender and e.kind != "Potion" else 0  # Tender: 1 less for each card before it
            attacks = c.attacks + sum(g.plays for g in gone if g.kind == "Attack")  # before this card
            skills = c.skills + sum(g.plays for g in gone if g.kind == "Skill")
            rest = [j for j in range(len(hand)) if j != i and j not in used and j not in out]
            gone_now = [j for j in rest if (e.exhausts_hand == "all" or not _is_attack(hand[j]))
                        and not (hand[j].effects and hand[j].effects.kind == "Potion")] if e.exhausts_hand else []
            spent = c.exhausted or bool(out) or any(g.exhaust or g.clears_hand and "xhaust" in g.text
                                                           or corrupt and g.kind == "Skill" for g in gone)
            burnt = 0 if e.kind == "Potion" else len(gone_now) + min(exhausts_picked(e), len(rest)) + (
                e.exhaust or corrupt and e.kind == "Skill")
            times = len(gone_now) if e.per_exhausted else 1
            if e.needs_ashes and c.ashes + len(out) + sum((g.exhaust or corrupt and g.kind == "Skill") + (g.clears_hand if "xhaust" in g.text else 0) for g in gone) < e.needs_ashes:
                continue  # Pact's End would do nothing
            if e.hurt_hits and (c.hurt or stung or any(g.self_loss for g in gone)):
                hits = e.hurt_hits
            if e.damage:
                hits *= times
            gives = e.energy + (e.spent_energy if spent else 0) + e.attack_energy * sum(_is_attack(hand[j]) for j in rest)
            gives += sum(hand[j].effects.left_energy for j in gone_now if hand[j].effects)
            agile = attacks // 3 - c.attacks // 3 if "dexterity" in relics.third_attack else 0
            # the number on the card counts the Strength from before this plan
            gain = max(0, e.block - less + agile + e.strength_block * strength) * times if e.block else 0
            if e.spent_block and spent:
                gain += max(0, e.spent_block - less + agile)
            if e.doubles_block:
                gain += block
            again = gain * e.replay
            if gain and e.kind != "Potion" and not given:  # only the first block card is doubled
                if c.double_in == 0:
                    gain *= c.double_by
                if not c.guarded and (c.unmovable or any(hand[j].name.startswith("Unmovable") for j in used)):
                    gain *= 2
            now_given = given or bool(gain) and e.kind != "Potion"
            if c.statuses.get("No Block") and e.kind != "Potion":
                gain = again = 0
            gain += again + on.get("ash", 0) * burnt
            if e.kind == "Attack":
                gain += (c.rage + sum(g.rage for g in gone)) * e.plays
            if card.x_cost:  # X: all the energy left, once per energy
                if energy < 1:
                    continue
                cost, hits = energy, max(1, e.hits) * (energy + relics.x_more)
            if cost > energy:
                continue
            targets = [j for j, f in enumerate(foes) if f.hp > 0] if e.needs_target else [None]
            for t in targets:
                sig = (card.name, t, card.bound)
                if sig in tried:
                    continue  # two copies of a card at one target lead to the same states
                tried.add(sig)
                nf = [_Foe(f.hp, f.incoming, f.vuln, f.weak, f.block, f.slippery, f.shell, f.ghost,
                           f.cap, f.thorns, f.spark, f.hits, f.asleep, f.skittish, f.back, f.stun, f.minion, f.crab,
                           f.slow, f.brood, f.flank, f.artifact, f.enrage, f.lives, f.anger, f.behind,
                           f.half, f.flutter, f.burrowed, f.unreal, f.ravenous, f.galvanic, f.binds, f.imbalanced) for f in foes]
                hit_targets = [j for j, f in enumerate(nf) if f.hp > 0] if e.all_enemies else ([t] if t is not None else [])
                left, sting = block, stung
                grown = told = 0  # Strength gained from Vulnerable, and times that Vulnerable was applied
                if paired:
                    _face(nf, t)
                for j in hit_targets * e.plays:
                    if e.damage:
                        potion = e.kind == "Potion"  # Strength and Vulnerable do not change a potion's damage
                        per = e.damage if potion else max(0, e.damage + strength - less + e.vuln_damage * nf[j].vuln)
                        if not potion and (nf[j].vuln or nf[j].slow):
                            per = int(per * (1.5 + relics.vulnerable + on.get("cruel", 0) / 100 if nf[j].vuln else 1) * (1 + 0.1 * (c.played + len(gone)) * nf[j].slow) + 1e-9)
                        for _ in range(hits * 2 if e.twice_vulnerable and nf[j].vuln else hits):
                            if nf[j].thorns and not potion and nf[j].hp > 0:  # the hit that kills it is paid for too
                                soak = min(left, nf[j].thorns)
                                left, sting = left - soak, sting + nf[j].thorns - soak
                            nf[j].take(per if potion or not nf[j].half else per // 2, 0 if potion else relics.boot)
                            if nf[j].flutter and e.kind == "Attack":
                                nf[j].flutter -= 1
                                if not nf[j].flutter:
                                    nf[j].half, nf[j].incoming = False, 0
                        nf[j].block, nf[j].skittish = nf[j].block + nf[j].skittish, 0
                    grown += e.vuln_strength * nf[j].vuln
                    laid = _debuff(nf[j], e.vulnerable)
                    nf[j].vuln += laid
                    told += bool(laid)
                    nf[j].weak += _debuff(nf[j], e.weak)
                    if e.saps and _debuff(nf[j], e.saps):
                        nf[j].incoming = max(0, nf[j].incoming - e.saps * nf[j].hits)
                if zap and e.kind == "Power":
                    shock = max((f.galvanic for f in nf if f.hp > 0), default=0) * e.plays
                    soak = min(left, shock)
                    left, sting = left - soak, sting + shock - soak
                if sting > stung and sting + sum(hand[j].effects.self_loss for j in used | {i} if hand[j].effects) >= c.hp:
                    continue  # it would kill the player
                more = Gain()
                if e.self_loss and on:
                    grown += on.get("rupture", 0)
                    for f in nf if "inferno" in on else ():
                        if f.hp > 0:
                            f.take(on["inferno"], 0)
                for n in range(1, e.plays + 1) if e.kind != "Potion" else ():
                    g = after_card(relics, e.kind, cost, burnt if n == 1 else 0, attacks + n, skills + n,
                                   c.powers + sum(g.kind == "Power" for g in gone) + n)
                    if g:
                        _relic_hits(nf, g)
                        more.block, more.strength, more.draw = more.block + g.block, more.strength + g.strength, more.draw + g.draw
                if relics.kill_energy and (n := sum(f.hp <= 0 < b.hp for f, b in zip(nf, foes))):
                    more.energy, more.draw = n, more.draw + n
                if relics.potion_strength and e.kind == "Potion":
                    more.strength += relics.potion_strength
                if enraged and e.kind == "Skill":
                    for f in nf:
                        if f.enrage and f.hp > 0:
                            f.anger += f.enrage * e.plays
                            f.incoming += int(f.enrage * e.plays * (1.5 if c.statuses.get("Vulnerable") else 1)) * f.hits if f.incoming else 0
                if crabs:
                    _enrage(nf, foes)
                if hungry:
                    _feast(nf, foes)
                if paired:
                    _face(nf, None)  # one of the two may be dead now
                kids.append((used | {i}, out | set(gone_now), energy - cost + gives + more.energy, nf, left + gain + more.block,
                             strength + e.strength + grown + more.strength, powers + (1 if e.kind == "Power" else 0),
                             draws + (0 if relics.no_draw else e.draw * times + more.draw + on.get("embrace", 0) * burnt + on.get("vicious", 0) * told), actions + [Action(i, t)],
                             taint + (sum(f.spark for f in foes if f.hp > 0) if e.kind == "Skill" else 0) * e.plays, sting, now_given))

    level = [(frozenset(), frozenset(), c.energy, start, c.block, 0, 0, 0, [])]
    look(*level[0])
    while level:
        kids: list[tuple] = []
        for state in level:
            grow(kids, *state)
        rated = [(r, state) for state in kids if (r := look(*state)) is not None]
        if len(rated) > WIDTH:  # the best as they stand, and those that lead to a kill: it may stop more than block does
            rated.sort(key=lambda x: -x[0])
            rest = sorted(rated[WIDTH // 2:], key=lambda x: -_force(x[1][2], x[1][3], x[1][5]))
            rated = rated[:WIDTH // 2] + rest[:WIDTH // 2]
        level = [state for _, state in rated]
    best.actions = _random_last(c, best.actions)
    if options is not None:
        for p in list(by_first.values()):
            p.actions = _random_last(c, p.actions)
            first = (hand[p.actions[0].card].name, p.actions[0].target)
            if first not in by_first or p.score > by_first[first].score:
                by_first[first] = p
        by_first = {(hand[p.actions[0].card].name, p.actions[0].target): p for p in
                    sorted(by_first.values(), key=lambda p: p.score)}  # one plan for each first play, the best
        options.extend(sorted(by_first.values(), key=lambda p: -p.score))
        now, _, after = rate(start, frozenset(), frozenset(), c.block, 0, 0, 0)
        options.append(Plan([], now, "end turn now", block_after=after))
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
