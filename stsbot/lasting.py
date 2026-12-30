"""Powers that act on later turns or on a trigger: what they do, by their text and by their icon.

Planner and lookahead both use this. Without it Corruption, Dark Embrace, Cruelty, Rupture, Inferno and Vicious counted
as "some Power": worth the same, whatever the deck and the hand could do with them.
"""

from __future__ import annotations

import re

# name -> (its text, group 1: the amount; the status it shows as on screen)
POWERS = {"strength": (r"start of your turn, gain (\d+) Strength", "Demon Form"),
          "energy": (r"Gain (\d+) Energy at the start of each turn", "Pyre"),
          "mantle": (r"start of your turn, lose 1 HP and gain (\d+) Block", "Crimson Mantle"),
          "plating": (r"Gain (\d+) Plating", "Plating"),
          "double": (r"first time you gain Block from a card each turn, (double)", "Unmovable"),
          "ash": (r"Whenever a card is Exhausted, gain (\d+) Block", "Feel No Pain"),
          "jugger": (r"Whenever you gain Block, deal (\d+) damage", "Juggernaut"),
          "embrace": (r"Whenever a card is Exhausted, draw (\d+) card", "Dark Embrace"),
          "corrupt": (r"Skills (cost) 0", "Corruption"),
          "cruel": (r"Vulnerable enemies take an additional (\d+)\s*%", "Cruelty"),
          "rupture": (r"Whenever you lose HP on your turn, gain (\d+) Strength", "Rupture"),
          "inferno": (r"Whenever you lose HP on your turn, deal (\d+) damage to ALL", "Inferno"),
          "vicious": (r"Whenever you apply Vulnerable, draw (\d+) card", "Vicious")}

# Those that change what other cards do in the same turn
TURN = ("ash", "embrace", "corrupt", "cruel", "rupture", "inferno", "vicious")
# What a card that is exhausted gives. Counted this turn and for the rest of the fight only once Corruption is in play: in
# simulated fights with a plain Exhaust deck it made the bot burn good cards too soon (6 HP worse per fight).
BURNING = ("ash", "embrace")
# Status -> the most it is ever seen with; above that, a piece of the icon was read as a digit in front (Demon Form 93 for 3)
MOST = {"Demon Form": 19, "Rupture": 19, "Dark Embrace": 9, "Vicious": 9, "Pyre": 9}
LEAST = {"cruel": 25}  # percent; a lower number was misread or not read


def powers_of(text: str) -> tuple:
    """((name, amount), ...) for a Power's text."""
    found = ((k, re.search(rx, text, re.I)) for k, (rx, _) in POWERS.items())
    return tuple((k, int(m.group(1)) if m.group(1).isdigit() else 1) for k, m in found if m)


def in_play(statuses: dict) -> dict[str, int]:
    """name -> amount for the Powers whose icons the player shows."""
    return {k: max(statuses[shown] or 1, LEAST.get(k, 1)) for k, (_, shown) in POWERS.items() if shown in statuses}


def exhausts_picked(e) -> int:
    """How many cards of the hand it exhausts one by one (True Grit, Burning Pact, Brand). e: cards.Effects."""
    return e.clears_hand if e.clears_hand and "xhaust" in e.text and not e.exhausts_hand else 0
