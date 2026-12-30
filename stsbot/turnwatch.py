"""What the bot itself knows about the turn and the screen does not show, or shows wrongly.

- The turn number. It is small and was read as 5, 9 and 3 on turns that follow each other, which broke everything that
  counts turns (the enemies' order of moves, for one).
- How many cards were played this turn. With Tender (Hunter Killer) each one lowers Strength and Dexterity by 1 until
  the end of the turn, so the order of the cards matters.
- Whether the next block card is doubled (Pael's Legion, then asleep on the next turn; Vambrace, once a fight; the Power
  Unmovable, the first one each turn). While it is, every card in hand shows the doubled number, but only the first
  one played gives it.
"""

from __future__ import annotations

import re

from .foresee import comes_back
from .newer import life
from .lasting import MOST, POWERS, powers_of
from .planner import CRAB_RAGE, WITHER_EVERY, WITHER_STEP
from .screen import SLOTH, Combat

TENDER = "Tender"
SMOGGY = "Smoggy"
# Living Fog brings a Gas Bomb with its move on turns 2, 4, ... that explodes at the end of the next turn. It was never read:
# three fights (runs up to 23) each cost 8 HP more than planned on turn 3.
FOG, GAS, GAS_HP = "living_fog", 8, 8
STUNS = ("Plow", "Shriek")  # the first time its HP falls to this number the enemy is stunned
BACK_IN = 2  # Reattach: a part killed on turn 1 stands there again on turn 3 (seen in runs 6, 11 and 13)
LASTING = [shown for _, shown in POWERS.values() if shown != "Plating"] + ["Barricade"]  # Powers in play never go away
FOR_GOOD = 80  # a debuff this high lasts the whole fight (the Queen and the Terror Eel give 99); lower ones can be misreads
STOCK_HP = 10  # how much more HP an Axebot has than the one whose place it takes
DOUBLERS = {"Pael's Legion": 2, "Vambrace": 0}  # relic -> turns until it doubles again (0: not in this fight)
KEEPS_HAND = "Retain Hand"
SERUM_TURNS = 2  # Stable Serum


def _hand(c: Combat) -> list[str]:
    return sorted(x.name.rstrip("+") for x in c.hand)


class TurnWatch:
    def __init__(self):
        self.turn: int | None = None  # the turn it is
        self.gap = 0  # how far the number read was from it
        self.ended: tuple | None = None  # (hand, energy) when the turn was ended, until the next one is seen
        self.now = self.at_end = None  # turn number as read, HP, block, energy, enemies' HP: at the last look and when the turn was ended
        self.cards = 0  # cards played this turn
        self.kinds = {"Attack": 0, "Skill": 0}  # and how many of each kind
        self.exhausted = False  # a card was exhausted this turn
        self.ashes = 0  # how many were exhausted this fight
        self.hurt = False  # a card has cost HP this turn
        self.sheltered, self.reflect = False, 0  # Colossus and Flame Barrier, played this turn
        self.gone: list[str] = []  # cards that will not be drawn again this fight: exhausted ones and Powers in play
        self.rage = 0  # Rage: block for each Attack this turn
        self.powers = 0  # Powers played this fight
        self.fresh: dict[str, tuple] = {}  # a Power just played -> (turn, amount): its icon may not be there at the next look
        self.tender = False
        self.asleep: dict[tuple, tuple] = {}  # (x, max HP) of an enemy -> (turn, Asleep, HP, Plating) as last read
        self.woken: set[tuple] = set()  # those that have slept and woken up
        self.chosen = ""  # the last card picked from a choice during the fight
        self.parts = (0, 0)  # (how many parts with Reattach there are, the turn of the last look)
        self.fallen: list[int] = []  # the turns in which those that are dead now were killed
        self.sloth = False
        self.smoggy = False
        self.above: list[tuple] = []  # (x, max HP) of enemies still above the HP at which they are stunned
        self.stunned: dict[tuple, int] = {}  # and the turn in which they fell to it
        self.aim: float | None = None  # x of the enemy the last aimed card or potion went to
        self.dealt = 0  # cards played this fight
        self.stripped: dict[tuple, int] = {}  # (x, max HP) of an enemy -> debuffs its Artifact has swallowed
        self.bound: list[str] | None = None  # the Bound cards still in hand; None: not looked at this turn
        self.bound_used = False
        self.raging = False  # both enemies with Crab Rage have been seen alive
        self.escapes = 0  # turns that Frantic Escape has added to the Sandpit
        self.first: dict[tuple, tuple] = {}  # (x, max HP) of an enemy -> (turn, HP, block) at the first look of that turn
        self.unmovable = False  # the Power Unmovable is in play
        self.guarded = False  # a card has given block this turn
        self.keep_until = 0  # the last turn after which the hand stays (Stable Serum)
        self.asleep_until = 0  # the first turn on which a block card is doubled again
        self.spent = False  # Vambrace has done its work
        self.both = False  # Pael's Legion and Vambrace double the same card
        self.block: int | None = None  # the least block the player has now, by counting; None: not known
        self.paid: int | None = None  # the energy before the last card, if it cost some: it has to fall
        self.unchecked = False  # a card was played since the last look at the energy
        self.unpaid = 0  # cards in a row that should have cost energy and did not
        self.block_doubted = False  # the number read was lower than that, and the screen is looked at once more
        self.walls: dict[tuple, tuple] = {}  # (x, max HP) of an enemy -> (turn, HP, its block by counting)
        self.icons = 0  # the most status icons of the player read at one look
        self.shown: dict[str, tuple] = {}  # status of the player -> (turn, number) as last read
        self.given: dict[tuple, dict] = {}  # (x, max HP) of an enemy -> {debuff the bot gave it: the turn it is gone}
        self.ritual: dict[tuple, tuple] = {}  # (x, max HP) of an enemy -> (turn, its Ritual, its Strength) as last read
        self.until: dict[str, int] = {}  # debuffs that last the whole fight -> the turn they would end on

    def see(self, c: Combat) -> int | None:
        """Put the turn number right. Returns the number that was read if it was wrong."""
        read, same = c.turn, (c.turn, c.hp, c.block, c.energy, [e.hp for e in c.enemies])
        if self.ended is not None and same == self.at_end and c.energy < c.max_energy:
            # Nothing has changed, the energy did not come back either: the turn has not ended. A card held by the pointer
            # had taken the click, and the hand without it looked like that of a new turn, twelve times over (2026-12-29).
            c.turn = self.turn
            return None
        self.now = same
        if self.turn is None:
            self.turn = max(1, read)
        elif self.ended is not None:
            hand, energy = self.ended
            if _hand(c) != hand or c.energy > energy or read == self.turn + 1:
                gap = read - (self.turn + 1)
                # The same distance on two turns: the number is right, and the first one of the fight was not.
                self.turn = read if gap and gap == self.gap and read > 0 else self.turn + 1
                self.gap = read - self.turn
                self.cards, self.ended, self.unpaid = 0, None, 0
                self.exhausted = self.guarded = self.hurt = self.sheltered = False
                self.reflect = 0
                self.bound, self.bound_used = None, False
                self.rage, self.block, self.block_doubted, self.paid = 0, None, False, None
                self.kinds = dict.fromkeys(self.kinds, 0)
        c.turn = self.turn
        return read if read != self.turn else None

    def stands_still(self, c: Combat) -> bool:
        """Three cards in a row did not cost what they should: they were not played, most likely because a choice is open
        that the bot does not know (Thinking Ahead, run 14; Touch of Insanity, run 16)."""
        if self.unchecked and self.paid is not None:
            self.unpaid = self.unpaid + 1 if c.energy >= self.paid else 0
        self.unchecked = False
        if self.unpaid < 3:
            return False
        self.unpaid = 0
        return True

    def own_block(self, c: Combat) -> str:
        """The shield's number is missed at times, or loses a digit (run 10: 0 read, 8 on screen). Nothing takes block
        away during the player's turn but Thorns, so it cannot be less than before plus the card just played. A number that
        is only a little lower stands: then the count is as likely to be wrong.
        Returns "again" to look once more, "counted" if c.block was put right, else ""."""
        n, least = c.block, self.block
        missing = least is not None and n < least and (
            2 * n <= least or len(str(n)) < len(str(least)) and str(n) in str(least))
        if missing and not self.block_doubted:
            self.block_doubted = True
            return "again"
        self.block_doubted = False
        if missing and self.paid is not None and c.energy >= self.paid:
            missing = False  # the card was not played after all (a prompt nobody knew was open, run 14)
        if missing:
            c.block = least
        self.block = c.block
        return "counted" if missing else ""

    def remember_sloth(self, c: Combat) -> None:
        """Sloth lasts all fight, but shows only once a card was played. It is known from the choice, or once seen."""
        self.sloth |= self.chosen == "Sloth" or "Sloth" in c.statuses
        if self.sloth:
            c.statuses["Sloth"] = SLOTH

    def for_good(self, name: str, n: int, monsters: list[dict | None]) -> bool:
        """This number of a debuff on the player is no misread: an enemy here gives that much. The debuffs that come with
        it are noted too, as not every icon in a long row is read (the Queen: 99 Frail, Weak and Vulnerable, run 20)."""
        if n < FOR_GOOD:
            return False
        for x in (x for m in monsters if m for x in m.get("moves") or []):
            much = {q["power"]: q["amount"] for q in x.get("effects") or [] if q.get("type") == "apply_power"
                    and q.get("target") == "player" and (q.get("amount") or 0) >= FOR_GOOD}
            if n <= much.get(name, 0):
                for q in much:
                    self.until.setdefault(q, (self.turn or 1) + n)
                return True
        return False

    def keep_icons(self, c: Combat) -> None:
        """Not every icon of a long row is read (run 20: 8 or so, 3 read). Powers in play stay as last read, Strength and
        Dexterity for the rest of the turn, and debuffs that last the whole fight are counted down."""
        for p, most in MOST.items():
            if c.statuses.get(p, 0) > most:
                c.statuses[p] = c.statuses[p] % 10 or self.shown.get(p, (0, 1))[1]
        for p in ("Strength", "Dexterity"):
            n, (turn, old) = c.statuses.get(p, 0), self.shown.get(p, (0, 0))
            if abs(n) > 50 or turn == c.turn and 0 < n < old and str(n) in str(old):  # Dexterity -62 was 2, and 12 became 1 (2026-12-29)
                del c.statuses[p]  # the last reading of this turn, if there is one, takes its place
        for p, (turn, n) in self.shown.items():
            if p not in c.statuses and (p in LASTING or turn == c.turn and p in ("Strength", "Dexterity")):
                c.statuses[p] = n
        self.shown.update({p: (c.turn, n) for p, n in c.statuses.items() if p in LASTING or p in ("Strength", "Dexterity")})
        for p, (turn, n) in self.fresh.items():  # Cruelty was missing at the look after it was played (run 23)
            if turn == c.turn and p not in c.statuses:
                c.statuses[p] = n
        for p, t in self.until.items():
            c.statuses[p] = max(1, t - c.turn)

    def end_turn(self, c: Combat) -> None:
        self.ended, self.at_end = (_hand(c), c.energy), self.now

    def doubles_in(self, relics: list[str]) -> tuple[int | None, int]:
        """(turns until a block card is doubled: 0 is now, None never; turns it then sleeps)"""
        self.both = "Pael's Legion" in relics and "Vambrace" in relics and not self.spent
        if "Pael's Legion" in relics:
            return max(0, self.asleep_until - (self.turn or 1)), DOUBLERS["Pael's Legion"]
        return (0, 0) if "Vambrace" in relics and not self.spent else (None, 0)

    def played(self, c: Combat, i: int) -> None:
        """Card i of the hand was played."""
        self.cards += 1
        self.dealt += 1
        if c.hand[i].bound:
            self.bound_used = True
            if self.bound and c.hand[i].name in self.bound:
                self.bound.remove(c.hand[i].name)
        self.unchecked = True
        e = c.hand[i].effects
        self.paid = c.energy if c.hand[i].cost and not (e is not None and (e.energy or e.attack_energy)) else None
        kind = e.kind if e is not None else ""
        if kind in self.kinds:
            self.kinds[kind] += e.plays
        self.powers += kind == "Power"
        if kind == "Power":
            self.fresh.update({POWERS[k][1]: (c.turn, n) for k, n in powers_of(e.text)})
        if e is not None:
            self.exhausted |= e.exhaust or bool(e.exhausts_hand) or bool(e.clears_hand and "xhaust" in e.text)
            self.hurt |= bool(e.self_loss)
            self.sheltered |= e.shelter
            self.reflect += e.reflect
            self.ashes += e.exhaust + (e.clears_hand if "xhaust" in e.text else 0)
            rage = self.rage  # what it was when this card was played
            self.rage += e.rage
            self.escapes += e.escape
            if e.exhaust or kind == "Power":
                self.gone.append(c.hand[i].name)
            if e.exhausts_hand:
                out = [x.name for j, x in enumerate(c.hand) if j != i and (
                    e.exhausts_hand == "all" or not (x.effects and x.effects.kind == "Attack"))]
                self.gone += out
                self.ashes += len(out)
        gives = e is not None and e.block and not (e.per_exhausted and all(  # Second Wind with nothing to exhaust
            x.effects and x.effects.kind == "Attack" for j, x in enumerate(c.hand) if j != i))
        self.guarded |= bool(gives)
        if e is None or e.damage and any(x.hp > 0 and x.statuses.get("Thorns") for x in c.enemies) or (
                re.search(r"\b(?:lose|remove)\b[^.]*\bBlock\b", e.text, re.I)):
            self.block = None
        elif self.block is not None and kind == "Attack":
            self.block += rage * e.plays
        if self.block is not None and gives and not c.statuses.get("No Block") and not re.search(r"\b(?:if|next turn)\b", e.text, re.I):
            times = (c.double_by if c.double_in == 0 else 1) * (2 if c.unmovable and not c.guarded else 1)
            self.block += e.block * times  # the block of the card was put back to what it gives alone (mark)
        self.unmovable |= c.hand[i].name.startswith("Unmovable")
        if gives and c.double_in == 0:
            self.asleep_until, self.spent = c.turn + DOUBLERS["Pael's Legion"], True

    def sleepers(self, c: Combat) -> list[int]:
        """Asleep and Plating of enemies still asleep are carried on by counting: after turn 1 their icons were not read
        (Lagavulin Matriarch), and she would look awake. Returns the enemies for which that was done."""
        out = []
        for i, e in enumerate(c.enemies):
            if e.hp <= 0:
                continue
            k = next((k for k in (*self.asleep, *self.woken) if k[1] == e.max_hp and abs(k[0] - e.x) < 0.04), (e.x, e.max_hp))
            n = e.statuses.get("Asleep", 0)
            if n:
                self.asleep[k] = (c.turn, n, e.hp, e.statuses.get("Plating") or self.asleep.get(k, (0, 0, 0, 0))[3])
            elif k in self.asleep:
                turn, n, hp, plating = self.asleep[k]
                n -= c.turn - turn
                if n <= 0 or e.hp < hp or e.incoming:  # awake
                    del self.asleep[k]
                    self.woken.add(k)
                    e.woken = True
                    continue
                e.statuses["Asleep"] = n
                if plating:
                    e.statuses.setdefault("Plating", max(0, plating - max(0, c.turn - max(turn, 2))))
                out.append(i)
            else:
                e.woken = k in self.woken
        return out

    def remaining(self, deck: list) -> list:
        """The deck without the cards that are gone for this fight. One upgraded during the fight has a "+" more."""
        left = list(deck)
        for name in self.gone:
            i = next((i for i, d in enumerate(left) if d.name == name),
                     next((i for i, d in enumerate(left) if d.name.rstrip("+") == name.rstrip("+")), None))
            if i is not None:
                del left[i]
        return left

    def reattach(self, c: Combat, monsters: list[dict | None]) -> None:
        """A killed part of a Decimillipede is no longer on the screen, but comes back while another one lives: count
        them. Fills in Combat.down, and the status, whose icon is seldom read."""
        alive = 0
        for e, m in zip(c.enemies, monsters):
            if m and not comes_back(m):
                e.statuses.pop("Reattach", None)  # another icon taken for it (Terror Eel, run 14)
            if e.hp > 0 and (n := comes_back(m)):
                e.statuses["Reattach"] = n
                alive += 1
        if not alive:
            return
        most, last = self.parts
        most = max(most, alive)
        self.fallen = [t for t in self.fallen if t + BACK_IN > c.turn]
        missing = most - alive
        # not seen dead on the turn itself: it was killed with that turn's last card
        self.fallen += [last if last and last < c.turn else c.turn] * (missing - len(self.fallen))
        self.fallen = self.fallen[:missing]  # what is back early was never dead, only missed by the last look: the newest
        self.parts = most, c.turn
        c.down = [max(1, t + BACK_IN - c.turn) for t in self.fallen]

    def skittish(self, c: Combat, monsters: list[dict | None]) -> None:
        """Skittish: after the first card that hits it in a turn (all hits of it) the enemy gains block. The status is
        the block still to come this turn, 0 once it was hit (run 15: Phantasmal Gardeners, whose block the plans did
        not count)."""
        for e, m in zip(c.enemies, monsters):
            n = starts_with(m, "Skittish") or e.statuses.get("Skittish", 0)
            if not n or e.hp <= 0:
                continue
            k = next((k for k in self.first if k[1] == e.max_hp and abs(k[0] - e.x) < 0.04), (e.x, e.max_hp))
            if self.first.get(k, (0,))[0] != c.turn:
                self.first[k] = c.turn, e.hp, e.block
            _, hp, block = self.first[k]
            e.statuses["Skittish"] = 0 if e.hp < hp or e.block > block else n

    def slippery(self, c: Combat, monsters: list[dict | None]) -> None:
        """Slippery that was not recognized: after Vantom's first hit its icon was "?" for the whole fight, and the plans
        counted 27 damage where 3 came (2026-12-29). Each hit takes 1 HP and one stack, so the HP lost tells what is left."""
        for e, m in zip(c.enemies, monsters):
            n = starts_with(m, "Slippery")
            left = n - (e.max_hp - e.hp) if n and e.hp > 0 else 0
            if left <= 0 or "Slippery" in e.statuses:
                continue
            if abs(e.statuses.get("?", -9) - left) <= 1:  # the number read is right: it is one more from Ascension 9 on
                left = e.statuses.pop("?")
            e.statuses["Slippery"] = left

    def remember_smoggy(self, c: Combat, monsters: list[dict | None]) -> None:
        """Smoggy (Living Fog): one Skill a turn. It has no number, so it is known from the monster's first move."""
        self.smoggy |= SMOGGY in c.statuses or c.turn > 1 and any(_gives(m, SMOGGY) for m in monsters if m)
        if self.smoggy:
            c.statuses[SMOGGY] = 1

    def drunk(self, name: str) -> None:
        if name == "Stable Serum":
            self.keep_until = max(self.keep_until, (self.turn or 1) + SERUM_TURNS - 1)

    def retains(self, c: Combat) -> None:
        """How many more turns the hand stays, by counting where the icon was not read."""
        if (n := self.keep_until - (self.turn or 1) + 1) > 0:
            c.statuses.setdefault(KEEPS_HAND, n)

    def aimed(self, c: Combat, target: int | None, effects=None, x_cost: bool = False) -> None:
        """A card or potion was aimed at this enemy: the player looks at it now (Back Attack)."""
        if target is not None:
            self.aim = c.enemies[target].x
        if effects is not None and effects.kind == "Potion" and effects.self_loss:  # Foul Potion: it hits the player's block too
            self.hurt |= not self.block or self.block < effects.self_loss
            self.block = None
        self.hit_walls(c, target, effects, x_cost)
        n = sum(bool(x) for x in (effects.vulnerable, effects.weak, effects.saps)) * effects.plays if effects is not None else 0
        for j, e in enumerate(c.enemies):
            if n and e.hp > 0 and (j == target or effects.all_enemies):
                k = self._who(self.stripped, e)
                self.stripped[k] = self.stripped.get(k, 0) + n
                if not e.statuses.get("Artifact"):
                    given = self.given.setdefault(self._who(self.given, e), {})
                    for p, much in (("Vulnerable", effects.vulnerable), ("Weak", effects.weak)):
                        if much:
                            given[p] = max(given.get(p, 0), c.turn) + much * effects.plays

    def hit_walls(self, c: Combat, target: int | None, e, x_cost: bool = False) -> None:
        """Take the damage of a card or potion off the enemies' block as it is counted."""
        if e is None or not (e.damage or e.slam):
            return
        for j, f in enumerate(c.enemies):
            k = self._who(self.walls, f)
            if k not in self.walls or not (j == target or e.all_enemies):
                continue
            if e.slam or not e.all_enemies and target is None:
                del self.walls[k]
                continue
            turn, hp, wall = self.walls[k]
            hits = e.hits * e.plays * (max(1, c.energy) if x_cost else 1)
            self.walls[k] = turn, hp, max(0, wall - int(e.damage * (1.5 if f.statuses.get("Vulnerable") else 1)) * hits)

    def count_walls(self, c: Combat, monsters: list[dict | None], gained: list[int] = ()) -> None:
        """An enemy's block loses its first digit at times: the Turret Operator's 25 was read as 5 for four turns, and two
        big attacks went into it for nothing (run 20). Rampart is known from the data; within a turn an enemy's block only
        falls by what was dealt to it. A number that is the counted one without its first digits is put right.
        gained: the block each one gave itself with its last move, where that is known (Aeonglass, run 21: 33, not read)."""
        rampart = max((starts_with(m, "Rampart") for e, m in zip(c.enemies, monsters) if m and e.hp > 0), default=0)
        for i, (e, m) in enumerate(zip(c.enemies, monsters)):
            if e.hp <= 0:
                continue
            k = self._who(self.walls, e)
            turn, hp, wall = self.walls.get(k, (0, 0, 0))
            if turn != c.turn:
                own = gained[i] if i < len(gained) else 0
                hp, wall = e.hp, 0 if self.cards else rampart if m and m.get("id") == "turret_operator" else own
            read = str(e.block)
            if e.hp == hp and wall > e.block and (e.block == 0 or str(wall).endswith(read)):
                e.block = wall
            self.walls[k] = c.turn, e.hp, e.block

    def debuffs(self, c: Combat) -> None:
        """Vulnerable and Weak that the bot gave an enemy, where the icon was not read: they lose 1 at the end of each turn.
        43 of 1386 cards in runs 18 to 22 did more than planned for that, often for a whole fight."""
        for e in c.enemies:
            if e.hp <= 0:
                continue
            given = self.given.setdefault(self._who(self.given, e), {})
            for p in ("Vulnerable", "Weak"):
                if n := e.statuses.get(p, 0):
                    given[p] = c.turn + n
                elif (n := given.get(p, 0) - c.turn) > 0:
                    e.statuses[p] = n

    def rituals(self, c: Combat) -> None:
        """Ritual never goes away and gives its Strength at the end of each turn. The enemy's name can lie over its icons and
        hide both (Devoted Sculptor, 2026-12-29): then they are carried on by counting."""
        for e in c.enemies:
            if e.hp <= 0:
                continue
            k = self._who(self.ritual, e)
            if n := e.statuses.get("Ritual", 0):
                self.ritual[k] = c.turn, n, e.statuses.get("Strength", 0)
            elif k in self.ritual:
                turn, n, strength = self.ritual[k]
                e.statuses["Ritual"] = n
                if more := strength + n * (c.turn - turn):
                    e.statuses.setdefault("Strength", more)

    @staticmethod
    def _who(known, e) -> tuple:
        """The key of this enemy: it can have moved a little."""
        return next((k for k in known if k[1] == e.max_hp and abs(k[0] - e.x) < 0.04), (e.x, e.max_hp))

    def traits(self, c: Combat, monsters: list[dict | None], ascension: int = 0, gained: list[int] = ()) -> None:
        """Powers that decide boss and elite fights, from the monster data: their icons have no number, or one too big to
        be believed (Plow 150). An enemy that has just fallen to its Plow or Shriek is marked as stunned."""
        self.count_walls(c, monsters, gained)
        self.debuffs(c)
        self.rituals(c)
        for e, m in zip(c.enemies, monsters):
            if m and (lives := life(m, e.max_hp)[0]):
                e.statuses["Adaptable"] = lives  # also of one that is down: it stands up again
            if not m or e.hp <= 0:
                continue
            if m.get("lives"):  # each life has its own powers
                own = {2: "Enrage", 1: "Painful Stabs", 0: "Nemesis"}[lives]
                for p in {"Enrage", "Painful Stabs", "Nemesis", "Adaptable"} - {own, "Adaptable" if lives else ""}:
                    e.statuses.pop(p, None)
                e.statuses[own] = next((_amount(q, ascension) for q in m.get("starting_powers") or [] if q.get("power") == own), 1)
            if n := starts_with(m, "Artifact"):  # its icon counts down, but is not always read
                e.statuses.setdefault("Artifact", n - self.stripped.get(self._who(self.stripped, e), 0))
                if e.statuses["Artifact"] <= 0:
                    del e.statuses["Artifact"]
            for p in ("Hex", "Dampen", "Chains of Binding"):  # they last while the one that gave them lives
                t = next((k for k, x in enumerate(m.get("moves") or [], 1) for q in x.get("effects") or [] if q.get("power") == p), 0)
                if t and c.turn > (2 if p == "Dampen" else 1):
                    c.statuses[p] = 3 if p == "Chains of Binding" else 1
            if starts_with(m, "Withering Presence"):
                c.wither = (6 if ascension >= 9 else 3) + WITHER_STEP * ((c.turn - 1) // 3)  # stronger after turns 3, 6, ...
                c.withered = self.dealt % WITHER_EVERY
            for p in ("Minion", "Slow", "Crab Rage", "Infested", "Back Attack", "Illusion", "Imbalanced", "Ravenous", "Galvanic",
                      "Surprise"):
                if n := next((_amount(q, ascension) for q in m.get("starting_powers") or [] if q.get("power") == p), 0):
                    e.statuses[p] = n
            self.normal(c, e, m, ascension)
            if n := _first_gain(m, "Sandpit", ascension):
                read = e.statuses.pop("Sandpit", 0) or c.statuses.get("Sandpit", 0)
                if c.turn > 1:  # one less at the end of every turn after the first
                    c.statuses["Sandpit"] = read or max(1, n + 2 - c.turn + self.escapes)
            for p in STUNS:
                n = _amount(next((q for q in m.get("starting_powers") or [] if q.get("power") == p), {}), ascension) or (
                    _first_gain(m, p, ascension) if c.turn > 1 else 0)
                if not n:
                    continue
                e.statuses.pop(p, None)
                k = next((k for k in (*self.above, *self.stunned) if k[1] == e.max_hp and abs(k[0] - e.x) < 0.04), (e.x, e.max_hp))
                if e.hp > n:
                    e.statuses[p] = n
                    if k not in self.above:
                        self.above.append(k)
                elif k in self.above:
                    self.above.remove(k)
                    self.stunned[k] = c.turn
                e.stunned = e.hp <= n and self.stunned.get(k) == c.turn
                if e.stunned:  # a small number near its icon was read as an attack (run 16)
                    e.intent_damage, e.intent_hits, e.intent_attack = 0, 1, None

    def normal(self, c: Combat, e, m: dict, ascension: int) -> None:
        """The same for normal enemies: powers that come and go, by the turn or by what is seen."""
        s = e.statuses
        if m.get("id") == FOG and e.hp > 0 and c.turn >= 3 and c.turn % 2 and not any(
                0 < x.max_hp <= GAS_HP for x in c.enemies):
            c.gas = GAS + (ascension >= 9)
        if n := starts_with(m, "Curl Up"):
            if e.hp < e.max_hp:  # it has curled up already
                s.pop("Curl Up", None)
            else:
                s["Curl Up"] = next(_amount(q, ascension) for q in m["starting_powers"] if q.get("power") == "Curl Up")
        if n := starts_with(m, "Escape Artist"):
            s["Escape Artist"] = max(1, n + 1 - c.turn)
        if n := starts_with(m, "Stock"):  # each new one has 10 more HP than the last (run 21: the third had 92)
            more = e.max_hp - max(m["hp"].get("max") or 0, m["hp"].get("asc_max") or 0 if ascension >= 8 else 0)
            if n > (came := max(0, -(-more // STOCK_HP))):
                s.setdefault("Stock", n - came)
        for x in m.get("moves") or []:
            for q in x.get("effects") or []:
                p = q.get("power")
                if p == "Burrowed" and e.block and c.turn > 2:  # nothing else gives it block
                    s[p] = 1
                elif p == "Flutter" and c.turn == 3 and e.incoming:
                    s.setdefault(p, q.get("amount") or 5)
                elif p == "Soar" and c.turn % 4 == 0:  # it lands with the attack of that turn
                    s[p] = 1
                elif p == "Constrict" and c.turn > 1:
                    s["Constricts"] = 1
                    c.statuses.setdefault(p, (q.get("amount") or 3) * (c.turn // 2))  # every other move of it adds as much

    def rage_left(self, c: Combat) -> None:
        """The Strength that the last crab gained when the other one died, if its icon was not read (run 16)."""
        crabs = [e for e in c.enemies if e.hp > 0 and "Crab Rage" in e.statuses]
        self.raging |= len(crabs) > 1
        if self.raging and len(crabs) == 1:
            crabs[0].statuses["Strength"] = max(crabs[0].statuses.get("Strength", 0), CRAB_RAGE[0])

    def chains(self, c: Combat) -> None:
        """Mark the Bound cards: the first 3 drawn each turn, which are the leftmost of a new hand (so it was all through
        run 20). The texts that say "Bound" are kept from turn to turn and can be out of date: they count only if the bot
        was started in the middle of a turn. And what a Wither in hand says it does: it grows."""
        c.wither = c.wither and next((h.effects.end_hurt for h in c.hand if h.name.startswith("Wither") and h.effects
                                      and h.effects.end_hurt), c.wither)
        n = c.statuses.get("Chains of Binding", 0)
        if not n:
            return
        if self.bound is None:
            self.bound = [h.name for h in c.hand[:n]] if not self.cards else [
                h.name for h in c.hand if h.effects and re.search(r"\bBound\b", h.effects.text)]
        left = list(self.bound)
        for h in c.hand:
            if h.name in left:
                h.bound = True
                left.remove(h.name)
        c.bound_used = self.bound_used

    def look(self, c: Combat) -> None:
        """Which way the player looks, where that matters (after traits)."""
        pair = [i for i, e in enumerate(c.enemies) if e.hp > 0 and "Back Attack" in e.statuses]
        if self.aim is None and len(pair) > 1 and c.turn <= 1:
            self.aim = max(c.enemies[i].x for i in pair)  # the fight starts facing right (run 16)
        near = [i for i in pair if self.aim is not None and abs(c.enemies[i].x - self.aim) < 0.06]
        c.facing = pair[0] if len(pair) == 1 else near[0] if near else None

    def mark(self, c: Combat, monsters: list[dict | None], bases: list[int]) -> None:
        """Fill in Tender and the doubled block. monsters: the enemies' data; bases: each card's block without statuses
        (0: not known). Block that shows doubled is put back to what the card itself gives."""
        self.keep_icons(c)
        self.tender |= TENDER in c.statuses or c.turn > 1 and any(_gives(m, TENDER) for m in monsters if m)
        if self.tender:
            c.tender = True
            c.statuses[TENDER] = self.cards
        self.unmovable |= "Unmovable" in c.statuses
        c.unmovable, c.guarded = self.unmovable, self.guarded
        if c.double_in is None and not self.unmovable:
            return
        # A text that could not be read comes from the deck or the starter list (it has a note) and is never doubled.
        lowered = self.cards if self.tender else 0
        block = [(card.effects, _times_shown(card.effects.block, base, c.statuses, lowered))
                 for card, base in zip(c.hand, bases)
                 if card.effects and card.effects.block and not card.effects.notes]
        c.double_by = 4 if self.both and c.double_in == 0 else 2
        if c.double_in is not None and not self.unmovable:  # the cards tell whether the relic is awake
            plain = "Dexterity" not in c.statuses and "Frail" not in c.statuses and not lowered
            seen = [n for _, n in block if n and plain]
            if c.double_in and 2 in seen:
                c.double_in = self.asleep_until = 0
            elif c.double_in == 0 and 1 in seen:
                c.double_in = 1 if c.double_every else None
                self.asleep_until, self.spent = c.turn + 1, True
            if c.double_in != 0:
                return
            c.double_by = 4 if 4 in seen else 2 if 2 in seen else c.double_by
        for e, n in block:
            n = n or (c.double_by if c.double_in == 0 else 2 if self.unmovable and not self.guarded else 1)
            e.block //= n
            e.spent_block //= n


def _times_shown(shown: int, base: int, statuses: dict[str, int], lowered: int = 0) -> int:
    """How often the block on a card counts what the card itself gives (1, 2 or 4). Kept texts can be from before or after
    the doubling, so each card is judged alone. lowered: what Tender takes off.
    0: the card's block without statuses is not known."""
    if not base:
        return 0
    n, share = statuses.get("Dexterity", 0), 0.75 if "Frail" in statuses else 1
    own = {max(1, int((base + d) * share)) for d in (n, -n, n - lowered)}  # the minus of a small number is not always read
    return min((abs(shown - k * x), k) for x in own for k in (1, 2, 4))[1]


def starts_with(m: dict | None, power: str) -> int:
    """The amount of a power the monster has from the start (0: it has none)."""
    return next((p.get("amount") or 0 for p in (m or {}).get("starting_powers") or []
                 if isinstance(p, dict) and p.get("power") == power), 0)


def _amount(p: dict, ascension: int) -> int:
    return (p.get("amount_asc") if p.get("amount_asc") and ascension >= (p.get("asc_level") or 99) else p.get("amount")) or 0


def _first_gain(m: dict, power: str, ascension: int) -> int:
    """How much of a power the monster gives itself with its first move."""
    first = (m.get("state_machine") or {}).get("initial")
    return next((_amount(q, ascension) for x in m.get("moves") or [] if x.get("id") == first for q in x.get("effects") or []
                 if q.get("power") == power and q.get("target") == "self"), 0)


def _gives(m: dict, power: str) -> bool:
    """Does the monster's first move put this power on the player?"""
    first = (m.get("state_machine") or {}).get("initial")
    return any(q.get("power") == power and q.get("target") == "player" for x in m.get("moves") or []
               if x.get("id") == first for q in x.get("effects") or [])
