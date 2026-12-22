"""What the bot itself knows about the turn and the screen does not show, or shows wrongly.

- The turn number. It is small and was read as 5, 9 and 3 on turns that follow each other, which broke everything that
  counts turns (the enemies' order of moves, for one).
- How many cards were played this turn. With Tender (Hunter Killer) each one lowers Strength and Dexterity by 1 until
  the end of the turn, so the order of the cards matters.
- Whether the next block card is doubled (Pael's Legion, then asleep on the next turn; Vambrace, once a fight). While it is,
  every card in hand shows the doubled number, but only the first one played gives it.
"""

from __future__ import annotations

from .screen import Combat

TENDER = "Tender"
DOUBLERS = {"Pael's Legion": 2, "Vambrace": 0}  # relic -> turns until it doubles again (0: not in this fight)


def _hand(c: Combat) -> list[str]:
    return sorted(x.name.rstrip("+") for x in c.hand)


class TurnWatch:
    def __init__(self):
        self.turn: int | None = None  # the turn it is
        self.gap = 0  # how far the number read was from it
        self.ended: tuple | None = None  # (hand, energy) when the turn was ended, until the next one is seen
        self.cards = 0  # cards played this turn
        self.kinds = {"Attack": 0, "Skill": 0}  # and how many of each kind
        self.exhausted = False  # a card was exhausted this turn
        self.rage = 0  # Rage: block for each Attack this turn
        self.powers = 0  # Powers played this fight
        self.tender = False
        self.asleep_until = 0  # the first turn on which a block card is doubled again
        self.spent = False  # Vambrace has done its work

    def see(self, c: Combat) -> int | None:
        """Put the turn number right. Returns the number that was read if it was wrong."""
        read = c.turn
        if self.turn is None:
            self.turn = max(1, read)
        elif self.ended is not None:
            hand, energy = self.ended
            if _hand(c) != hand or c.energy > energy or read == self.turn + 1:
                gap = read - (self.turn + 1)
                # The same distance on two turns: the number is right, and the first one of the fight was not.
                self.turn = read if gap and gap == self.gap and read > 0 else self.turn + 1
                self.gap = read - self.turn
                self.cards, self.ended = 0, None
                self.exhausted, self.rage = False, 0
                self.kinds = dict.fromkeys(self.kinds, 0)
        c.turn = self.turn
        return read if read != self.turn else None

    def end_turn(self, c: Combat) -> None:
        self.ended = _hand(c), c.energy

    def doubles_in(self, relics: list[str]) -> tuple[int | None, int]:
        """(turns until a block card is doubled: 0 is now, None never; turns it then sleeps)"""
        if "Pael's Legion" in relics:
            return max(0, self.asleep_until - (self.turn or 1)), DOUBLERS["Pael's Legion"]
        return (0, 0) if "Vambrace" in relics and not self.spent else (None, 0)

    def played(self, c: Combat, i: int) -> None:
        """Card i of the hand was played."""
        self.cards += 1
        e = c.hand[i].effects
        kind = e.kind if e is not None else ""
        if kind in self.kinds:
            self.kinds[kind] += 1
        self.powers += kind == "Power"
        if e is not None:
            self.exhausted |= e.exhaust or bool(e.exhausts_hand) or bool(e.clears_hand and "xhaust" in e.text)
            self.rage += e.rage
        gives = e is not None and e.block and not (e.per_exhausted and all(  # Second Wind with nothing to exhaust
            x.effects and x.effects.kind == "Attack" for j, x in enumerate(c.hand) if j != i))
        if gives and c.double_in == 0:
            self.asleep_until, self.spent = c.turn + DOUBLERS["Pael's Legion"], True

    def mark(self, c: Combat, monsters: list[dict | None], bases: list[int]) -> None:
        """Fill in Tender and the doubled block. monsters: the enemies' data; bases: each card's block without statuses
        (0: not known). Block that shows doubled is put back to what the card itself gives."""
        self.tender |= TENDER in c.statuses or c.turn > 1 and any(_gives_tender(m) for m in monsters if m)
        if self.tender:
            c.tender = True
            c.statuses[TENDER] = self.cards
        # A text that could not be read comes from the deck or the starter list (it has a note) and is never doubled.
        block = [(card.effects, base) for card, base in zip(c.hand, bases)
                 if card.effects and card.effects.block and not card.effects.notes]
        if c.double_in is None:
            return
        plain = "Dexterity" not in c.statuses and "Frail" not in c.statuses and not (self.tender and self.cards)
        if c.double_in:  # it should be asleep, but the cards tell
            if not (plain and any(base and e.block >= 2 * base for e, base in block)):
                return
            c.double_in = self.asleep_until = 0
        elif plain and any(base and e.block <= base for e, base in block):
            c.double_in = None if not c.double_every else 1  # the cards show no doubling: it is asleep after all
            self.asleep_until, self.spent = c.turn + 1, True
            return
        for e, _ in block:
            e.block //= 2
            e.spent_block //= 2


def _gives_tender(m: dict) -> bool:
    """Is this the first thing the monster does?"""
    first = (m.get("state_machine") or {}).get("initial")
    return any(q.get("power") == TENDER and q.get("target") == "player" for x in m.get("moves") or []
               if x.get("id") == first for q in x.get("effects") or [])
