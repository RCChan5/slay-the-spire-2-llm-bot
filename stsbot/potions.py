"""Potions: read the belt, and decide when to use one.

Rules (the user's, 2026-12-22): the belt is read once, at the start of each fight; with an empty belt there is
nothing to think about. Potions are for elites and bosses. When every slot is full, one is spent in any fight, so
the next potion reward has room. In an emergency (the coming attacks would kill even after the best plays)
whatever helps is used, in any fight. The LLM plans potions together with the cards (brain.decide_fight);
choose_potion is the rule used without it. A potion reward with a full belt replaces the weakest potion if the
new one is better.

Using a potion: click its slot, then the first button of the menu (Throw or Drink; Discard is below it); a potion
aimed at one enemy is then dropped on that enemy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np

from .cards import Effects, parse

# When to spend potions, besides emergencies.
SPEND_IN = ("elite", "boss")  # kinds of fight
SPEND_WHEN_FULL = True  # in any fight while every slot is full

SLOT_X = 0.276  # the first belt slot, fractions of the window (measured at 2562x1440)
SLOT_DX = 0.0325  # from one slot to the next
MAX_SLOTS = 6
SLOT_Y = 0.0356
MENU_FIRST_DY = 0.14  # the menu's first button (Throw / Drink) sits this far below the slot
OUT_OF_HAND = re.compile(r"\b(exhaust|discard)\b.{0,20}\bcards?\s*(in|from)\s*your\s*hand", re.I)  # Ashwater: Withers and Burns go
AUTOMATIC = re.compile(r"\bwould die\b|\bwhen you die\b", re.I)  # works by itself: not one to drink
CARD_CHOICE = re.compile(r"choose\s*(1|one)\s*of", re.I)  # Power Potion: "Choose 1 of 3 random Power cards ..."


@dataclass
class Potion:
    slot: int
    x: float
    name: str = ""
    text: str = ""
    effects: Effects | None = None

    failed: bool = False  # the game would not let it be used in this fight

    @property
    def use_point(self) -> tuple[float, float]:
        return self.x, SLOT_Y + MENU_FIRST_DY

    @property
    def usable(self) -> bool:
        return bool(self.text) and not self.failed and not AUTOMATIC.search(self.text)

    @property
    def opens_choice(self) -> bool:
        return bool(CARD_CHOICE.search(self.text))

    @property
    def needs_target(self) -> bool:
        """Thrown at one enemy. Also for effects the parser does not know ("Apply 6 Poison")."""
        e = self.effects
        if e is None or e.all_enemies:
            return False
        return e.needs_target or bool(re.search(r"\bApply\s*\d+", self.text, re.I))


def slot_x(i: int) -> float:
    return SLOT_X + SLOT_DX * i


def slot_count(ascension: int) -> int:
    return 2 if ascension >= 4 else 3  # A4 Tight Belt: one fewer slot


def belt_slots(img: np.ndarray, ascension: int) -> int:
    """How many slots the belt has, from the width of its dark panel (relics can add slots); the ascension's
    number if the panel is not seen."""
    H, W = img.shape[:2]
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    bar = float(grey[int(0.0356 * H), int(0.245 * W)])  # the top bar just left of the panel
    if bar < 30:
        return slot_count(ascension)
    n = 0
    for i in range(MAX_SLOTS):
        x0, x1 = int((slot_x(i) - 0.011) * W), int((slot_x(i) + 0.011) * W)
        # Above and below the icon the panel shows; an icon or its glow never covers all of it.
        rows = grey[[int(0.013 * H), int(0.0605 * H)], x0:x1]
        if float(np.percentile(rows, 25)) > 0.7 * bar:
            break
        n += 1
    return n if 1 <= n < MAX_SLOTS else slot_count(ascension)


def _slot_patch(img: np.ndarray, i: int) -> np.ndarray:
    H, W = img.shape[:2]
    cx, cy, r = int(slot_x(i) * W), int(SLOT_Y * H), int(0.011 * W)
    return img[cy - r:cy + r, cx - r:cx + r]


def belt_visible(img: np.ndarray, ascension: int) -> bool:
    """False while something (the pause menu) covers or dims the belt: its slots are then nearly black, where even
    an empty slot has a grey mean of about 45."""
    return any(cv2.cvtColor(_slot_patch(img, i), cv2.COLOR_BGR2GRAY).mean() >= 35
               for i in range(belt_slots(img, ascension)))


def filled_slots(img: np.ndarray, ascension: int) -> list[int]:
    """Indexes of slots that hold a potion: its icon has bright pixels, white ones too (Potion of Binding). An empty
    slot is a grey outline, never brighter than 90 of 255. (Measured on 21 slots: 28 to 65% against 0% over 150.)"""
    return [i for i in range(belt_slots(img, ascension))
            if float((_slot_patch(img, i).max(axis=2) > 150).mean()) > 0.1]


def make_potion(slot: int, name: str, text: str) -> Potion:
    return Potion(slot, slot_x(slot), name, text, parse(text, "Potion"))


def from_tooltip(slot: int, text: str) -> Potion:
    """Tooltip text is the name, then the effect."""
    words = text.split()
    # The name is the leading words up to the first effect verb.
    verbs = {"deal", "gain", "apply", "draw", "heal", "add", "upgrade", "lose", "play", "choose", "at", "the", "your",
             "exhaust", "discard", "put", "when", "whenever", "double", "obtain", "increase", "triple", "all", "this", "take"}
    cut = next((k for k, w in enumerate(words) if w.lower() in verbs), len(words))
    name, effect = " ".join(words[:cut]), " ".join(words[cut:])
    return make_potion(slot, name, effect)


def lasting_value(text: str, incoming: int, block: int, hp: int, foes_alive: int, passing: bool) -> float:
    """What a potion does beyond the effects of cards, in HP saved, roughly. Wordings differ between sources: only the part
    that names the effect is looked for."""
    def num(pat: str) -> int:
        m = re.search(pat, text, re.I)
        return int(m.group(1)) if m else 0

    through = max(0, incoming - block)  # what still comes in this turn
    v = (1.0 if passing else 3) * num(r"(\d+)\s*Dexterity")
    v += 2.5 * num(r"(\d+)\s*Plating")
    v += 2 * num(r"Gain\s*(\d+)\s*Regen")
    v += 2.5 * num(r"Gain\s*(\d+)\s*Thorns")
    v += 6 * num(r"(\d+)\s*Ritual")
    v += 1.0 * num(r"Gain\s*(\d+)\s*Max HP")
    v += 0.5 * num(r"next turn,? gain\s*(\d+)\s*Block")
    v += 3 * 0.8 * num(r"loses?\s*(\d+)\s*HP at the end of")  # Powdered Demise, over about three turns
    v += 1.4 * min(through, num(r"enem\w* loses?\s*(\d+)\s*Strength") * (foes_alive if re.search(r"\bALL\b", text) else 1))
    v += 1.4 * min(through, 2 * block) * bool(re.search(r"\bTriple your Block", text, re.I))
    v += 1.4 * through * bool(re.search(r"\d\s*(Buffer|Intangible)\b", text, re.I)) * 0.8
    share = num(r"(\d+)%\s*less damage")
    v += share / 100 * (1.4 * through + 25)  # Beetle Juice: this turn and the next three
    v += 10 * bool(re.search(r"next Attack deals (?:triple|3)|next card[^.]*(?:extra|additional) time|extra turn", text, re.I))
    return v


def potion_value(p: Potion, incoming: int, block: int, hp: int, max_hp: int, foes_alive: int,
                 lowest_foe_hp: int) -> float:
    """How much using this potion now helps."""
    e = p.effects
    if e is None:
        return 0.0
    v = 0.0
    if e.damage:
        dmg = e.damage * e.hits * (foes_alive if e.all_enemies else 1)
        v += dmg * 0.8
        if e.damage * e.hits >= lowest_foe_hp:
            v += 8  # finishes an enemy
    if e.block:
        v += min(e.block, max(0, incoming - block)) * 1.4
    passing = re.search(r"\blose\s*\d+\s*(Strength|Dexterity)", p.text, re.I)  # Flex, Speed Potion: gone after this turn
    v += (1.5 if passing else 4) * e.strength + 2 * e.vulnerable + 2 * e.weak + 1.5 * e.draw + 3 * e.energy
    m = re.search(r"Heal\s*(\d+)\s*(%)?", p.text, re.I)
    if m:
        heal = min(int(m.group(1)) * (max_hp / 100 if m.group(2) else 1), max_hp - hp)
        v += heal * (1.2 if hp < 0.5 * max_hp else 0.3)
    v += lasting_value(p.text, incoming, block, hp, foes_alive, bool(passing))
    if e.self_loss:  # Foul Potion hits the player too
        v -= 1000 if e.self_loss >= hp else e.self_loss
    return v


@dataclass
class PotionChoice:
    potion: Potion | None
    target: int | None
    why: str


def spend_reason(fight: str, held: int, slots: int, taken: int, hp: int) -> str:
    """Why potions are worth considering now: "emergency", "elite", "boss" or "full"; "" to keep them.
    taken: the HP this turn still costs after the best plays."""
    if held and taken >= hp:
        return "emergency"
    if held and fight in SPEND_IN:
        return fight
    if held and SPEND_WHEN_FULL and held >= slots:
        return "full"
    return ""


def choose_potion(potions: list[Potion], reason: str, incoming: int, block_after: int, hp: int, max_hp: int,
                  enemies_hp: list[int], cards_hurt: int = 0) -> PotionChoice:
    """The rules' choice of a potion to use now, if any. reason: from spend_reason. block_after: block once the
    planned cards are played. cards_hurt: what curses and status cards in hand will do to the player this turn."""
    alive = [i for i, h in enumerate(enemies_hp) if h > 0]
    potions = [p for p in potions if p.usable]
    if not potions or not reason or not alive:
        return PotionChoice(None, None, "")
    lowest = min(alive, key=lambda i: enemies_hp[i])
    through = min(cards_hurt, max(0, incoming + cards_hurt - block_after))

    def worth(p: Potion) -> float:
        v = potion_value(p, incoming, block_after, hp, max_hp, len(alive), enemies_hp[lowest])
        v += 1.4 * through * bool(OUT_OF_HAND.search(p.text))
        return max(v, 3.0) if p.opens_choice and reason != "emergency" else v

    best = max(potions, key=worth)
    if worth(best) <= (2.0 if reason in SPEND_IN else 0.5):
        return PotionChoice(None, None, "no potion helps right now")
    why = {"emergency": f"emergency: would take {max(0, incoming - block_after)} with {hp} HP",
           "full": "the belt is full: making room"}.get(reason, f"{reason} fight")
    return PotionChoice(best, lowest if best.needs_target else None,
                        f"{why}; use {best.name or 'potion'} ({best.text})")


def general_worth(p: Potion) -> float | None:
    """How good a potion is to carry, against two enemies attacking for 15. None: the rules cannot tell."""
    v = potion_value(p, 15, 0, 50, 80, 2, 40)
    if AUTOMATIC.search(p.text):
        return 30.0  # a second life
    return v if v > 0.5 else 8.0 if p.opens_choice else None


def weakest_to_replace(new: Potion, held: list[Potion]) -> int | None:
    """The rules' choice of a held potion to throw out for the new one (index into held), or None."""
    v = general_worth(new)
    known = [(general_worth(p), i) for i, p in enumerate(held) if general_worth(p) is not None]
    if v is None or not known:
        return None
    low, i = min(known)
    return i if v > low + 2 else None
