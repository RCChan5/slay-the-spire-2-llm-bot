"""Waterfall Giant (act 1 boss): at 0 HP it does not die yet. It cannot be hurt any more, does nothing for one enemy
turn, and at the end of the player's next turn explodes for its Steam Eruption (15, later 39 and more), which block
absorbs. Its health bar shows no numbers then, so the screen reads as a fight without enemies: on 2026-12-22 the bot
ended both turns with block cards in hand and lost a won fight at 37 HP.
"""

from __future__ import annotations

from .screen import Combat, Enemy

NAME = "Waterfall Giant"
POWER = "Steam Eruption"
ERUPTING = "Erupting"  # the status given to the stand-in enemy: it takes no damage
MIN_STEAM = 15  # what it starts with; its other status numbers stay lower
STAND_IN_HP = 9999


class Eruption:
    def __init__(self):
        self.steam = 0
        self.alive_turn = 0  # the last turn it was seen with HP; 0: not in this fight
        self.place = (0.75, 0.7)
        self.warned = False

    @staticmethod
    def expected(turn: int, ascension: int = 0) -> int:
        """15 (20 from Ascension 9) on its first turn, 3 more on every later one."""
        return (20 if ascension >= 9 else 15) + 3 * (turn - 2) if turn >= 2 else 0

    def see(self, e: Enemy, turn: int, ascension: int = 0) -> None:
        """The boss, alive on this turn."""
        self.alive_turn, self.place = turn, (e.x, e.y)
        self.steam = max(e.statuses.get(POWER, 0), self.expected(turn, ascension))

    def stand_in(self, c: Combat) -> Enemy | None:
        """The boss after 0 HP, as an enemy that takes no damage and attacks for its Steam Eruption. None while an
        enemy lives, or in any other fight."""
        if not self.alive_turn or any(0 < e.hp and e.max_hp < STAND_IN_HP for e in c.enemies):
            return None
        # On the turn it falls it is only stunned. When unsure (it fell in the enemy turn) the next turn counts.
        now = c.turn > self.alive_turn
        return Enemy(STAND_IN_HP, STAND_IN_HP, *self.place, intent_damage=self.steam if now else 0,
                     intent_attack=now, statuses={ERUPTING: self.steam})


def prompt_line(e: Enemy, name: str) -> str:
    """What Qwen4 is told about it, "" for other enemies."""
    if ERUPTING in e.statuses:
        n = e.statuses[ERUPTING]
        if e.incoming:
            return (f"   IT EXPLODES FOR {n} AT THE END OF THIS TURN, then the fight is won. It takes no damage: attacks do "
                    "nothing. Play ALL the block you can (and block potions) until block covers it.")
        return (f"   DEFEATED, but it explodes for {n} at the end of your NEXT turn. It takes no damage and does nothing "
                "this turn: attacks and block are wasted now. Keep block potions for the next turn.")
    if name == NAME:
        n = e.statuses.get(POWER, 0)
        return (f"   STEAM ERUPTION{f' {n}' if n else ''}: at 0 HP it waits one turn, then explodes for this number, and "
                "it grows by 3 a turn. Your HP plus one turn's block must be above it when it falls, so protect "
                "your HP and keep a block potion for that turn.")
    return ""
