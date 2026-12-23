"""A card's text after the player's Strength, Dexterity, Weak or Frail changed, without hovering the card again.

The game prints the changed numbers on every card, so the bot used to hover the whole hand after each change: about half
a second a card, many times a fight for a deck that gains Strength from losing HP (run 16). The new numbers can be worked
out from the last text that was read and the card file. The bot still reads one card of each kind after a change and
compares it (bot.card_text); if it does not fit, it reads them all.
"""

from __future__ import annotations

import re

DAMAGE = re.compile(r"(\bDeal\s*)(\d+)(\s*damage)", re.I)
BLOCK = re.compile(r"((?:^|\.\s*)Gain\s*)(\d+)(\s*Block)", re.I)
# Texts whose numbers follow other rules
SPECIAL = re.compile(r"\b(?:Strength|Dexterity|whenever|next turn|for each|additional|equal|Strikes?)\b", re.I)


def shown(base: int, more: int, less: bool) -> int:
    """The number on a card. more: Strength or Dexterity. less: Weak or Frail."""
    n = max(0, base + more)
    return int(n * 0.75) if less else n


def _numbers(kind: str, text: str) -> dict[str, re.Pattern] | None:
    """The numbers in the text that change with the player's statuses; None if that cannot be said for sure."""
    found = {}
    if kind == "Power" or not re.search(r"\d+\s*(?:damage|Block)", text, re.I):
        return found
    if SPECIAL.search(text) or kind not in ("Attack", "Skill"):
        return None
    for what, rx in (("damage", DAMAGE), ("block", BLOCK)):
        every = len(re.findall(rf"\d+\s*{what}\b", text, re.I))
        if every != len(rx.findall(text)) or every > 1 or every and what == "damage" and kind != "Attack":
            return None
        if every:
            found[what] = rx
    return found


def derive(kind: str, text: str, before: dict[str, int], now: dict[str, int], plain: str) -> tuple[str, set[str]] | None:
    """(the text with the numbers for the statuses `now`, which kinds of numbers changed: "damage", "block"), from the text
    read under the statuses `before`. plain: the card file's text. None: hover it."""
    if not text:
        return None
    numbers = _numbers(kind, text)
    if numbers is None:
        return None
    changed = set()
    for what, rx in numbers.items():
        base = rx.search(" ".join(plain.split()))
        add, cut = ("Strength", "Weak") if what == "damage" else ("Dexterity", "Frail")
        if base is None or int(rx.search(text).group(2)) != shown(int(base.group(2)), before.get(add, 0), cut in before):
            return None  # a relic or an enchantment changes it too
        if (before.get(add, 0), cut in before) != (now.get(add, 0), cut in now):
            changed.add(what)
        n = shown(int(base.group(2)), now.get(add, 0), cut in now)
        text = rx.sub(lambda m: f"{m.group(1)}{n}{m.group(3)}", text)
    return text, changed
