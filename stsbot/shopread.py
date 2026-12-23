"""Reading the shop screen: where everything is, what it costs, and the tooltips of relics and potions.

Measured on 1867x1050 pictures of a shop (game v0.111.1). The wares always sit in the same places: five class cards on
top, two colourless cards below, three relics, three potions, and the card removal service. A thing for sale
is recognised by its price; one that is sold has none. Cards show their name and text; relics and potions
only show them in a tooltip while the mouse is on them. The merchant's hand points at the hovered thing and
hides what is above it, so prices are read with the mouse parked at the side.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

import cv2
import numpy as np

from . import context as cx
from .deckview import clean_name
from .ocr import Line
from .screen import FRAC, join_text

MERCHANT = (0.71, 0.55)  # click him to open the wares
BACK = (0.038, 0.723)  # the red arrow that closes the wares, and the removal's card list
PARK = (0.984, 0.5)  # a place for the mouse that points at nothing

# (x, y) of the thing itself and the y of its price; the price is up to 0.012 right of the thing.
SLOTS = {
    "card": [(x, 0.35, 0.503) for x in (0.227, 0.364, 0.500, 0.635, 0.773)]
            + [(x, 0.69, 0.850) for x in (0.261, 0.404)],
    "relic": [(x, 0.616, 0.671) for x in (0.517, 0.594, 0.673)],
    "potion": [(x, 0.757, 0.802) for x in (0.515, 0.594, 0.671)],
    "removal": [(0.775, 0.713, 0.823)],
}
# The Fake Merchant ("The Merchant???", a "?" room from act 2 on) sells only relics, six of these nine, on a green cloth.
# Measured on pictures of run 22: the price stands left of and below the relic.
FAKES = {"Anchor???": "Start each combat with 4 Block.", "Blood Vial???": "At the start of each combat, heal 1 HP.",
         "Happy Flower???": "Every 5 turns, gain 1 Energy.", "Lee's Waffle???": "Upon pickup, heal 10% of your HP.",
         "Mango???": "Upon pickup, raise your Max HP by 3.", "Orichalcum???": "If you end your turn without Block, gain 3 Block.",
         "Snecko Eye???": "Start each combat Confused.", "Strike Dummy???": "Cards containing \"Strike\" deal 1 additional damage.",
         "Venerable Tea Set???": "Whenever you enter a Rest Site, start the next combat with an additional 1 Energy."}
FAKE_AT = ((0.535, 0.245), (0.675, 0.315), (0.467, 0.520), (0.609, 0.583), (0.784, 0.504), (0.511, 0.828))
FAKE_PRICE = (-0.012, 0.077)
FAKE = 10  # his slots count from here
NAME_DY = -0.103  # a card's name, type label and text, from the card's middle
LABEL_DY = 0.016
TEXT_DY = (0.035, 0.135)
PRICE = re.compile(r"^\D{0,2}(\d{2,3})$")  # the coin before it is sometimes read as a letter


@dataclass
class Ware:
    kind: str  # "card", "relic", "potion" or "removal", as in shop.Purchase
    slot: int
    price: int
    x: float  # where to point and click, fractions of the window
    y: float
    name: str = ""
    card_kind: str = ""
    text: str = ""

    @property
    def fake(self) -> bool:
        return self.slot >= FAKE


def read_fakes(lines: list[Line], W: int, H: int) -> list[Ware]:
    """The Fake Merchant's relics that still have a price."""
    out = []
    for i, (x, y) in enumerate(FAKE_AT):
        m = next((m for l in lines if abs(l.center[0] / W - x - FAKE_PRICE[0]) < 0.02
                  and abs(l.center[1] / H - y - FAKE_PRICE[1]) < 0.02 and (m := PRICE.match(l.text.strip()))), None)
        if m:
            out.append(Ware("relic", FAKE + i, int(m.group(1)), x, y))
    return out


def fake_name(lines: list[Line]) -> str:
    """Which of his relics a tooltip names; "" if none or more than one."""
    def letters(s):
        return re.sub(r"[^a-z]", "", s.lower())
    table = {letters(n): n for n in FAKES}
    found = {table[k] for l in lines for k in difflib.get_close_matches(letters(l.text), table, n=1, cutoff=0.85)}
    return found.pop() if len(found) == 1 else ""


def read_wares(lines: list[Line], W: int, H: int) -> list[Ware]:
    """Everything with a price. Cards come with name and text (name "" if it could not be read)."""
    at = [(l, l.center[0] / W, l.center[1] / H) for l in lines]
    out = []
    for kind, slots in SLOTS.items():
        for i, (x, y, price_y) in enumerate(slots):
            m = next((m for l, fx, fy in at if -0.01 < fx - x < 0.03 and abs(fy - price_y) < 0.012
                      and (m := PRICE.match(l.text.strip()))), None)
            if m is None:
                continue
            w = Ware(kind, i, int(m.group(1)), x, y)
            if kind == "card":
                near = [(l, fy - y) for l, fx, fy in at if abs(fx - x) < 0.06]
                name = " ".join(l.text.strip() for l, dy in sorted(near, key=lambda t: t[0].box[0])
                                if abs(dy - NAME_DY) < 0.015 and re.search(r"[A-Za-z]{2}", l.text))
                w.name = cx.proper_name(clean_name(name)) if name else ""
                w.name = "" if w.name == "Unknown card" else w.name
                w.card_kind = next((l.text.strip() for l, dy in near if abs(dy - LABEL_DY) < 0.012), "")
                w.text = join_text([l for l, dy in near if TEXT_DY[0] < dy < TEXT_DY[1]], H)
            out.append(w)
    if len(out) < 2 and len(fakes := read_fakes(lines, W, H)) >= 2:  # one of his prices is where a relic's stands here
        return fakes
    return out


def wares_open(lines: list[Line], W: int, H: int) -> bool:
    """The merchant's wares are on screen: two or more prices in their places. Fights have health bars, the
    shop's room has Proceed, and a prompt at the bottom belongs to a card list on top of the wares."""
    for l in lines:
        fy, t = l.center[1] / H, l.text.strip().lower()
        if fy > 0.1 and (FRAC.match(t) or t == "proceed" or (fy > 0.9 and t.startswith("choose"))):
            return False
    return len(read_wares(lines, W, H)) >= 2


def in_room(lines: list[Line], W: int, H: int) -> bool:
    """Proceed at the bottom right, as in the shop's room (0.894, 0.761). An event has its own under its text."""
    return any(l.text.strip().lower() == "proceed" and l.center[0] / W > 0.8 and l.center[1] / H > 0.7 for l in lines)


def merchant_here(img: np.ndarray) -> bool:
    """The merchant's blue robe, in the shop's room with the wares closed. Measured: 0.55 of the patch in the
    shop, at most 0.07 in 20 pictures of other rooms, but 0.57 under water (The Sunken Statue): ask in_room too."""
    H, W = img.shape[:2]
    hsv = cv2.cvtColor(img[int(0.47 * H):int(0.7 * H), int(0.65 * W):int(0.755 * W)], cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return float(((h > 100) & (h < 116) & (s > 140) & (v > 80)).mean()) > 0.3


def tooltip_region(w: Ware) -> tuple[float, float, float, float]:
    """Where a relic's or potion's tooltip shows (x0, x1, y0, y1): left of it. At the Fake Merchant's: around it."""
    if w.fake:
        return max(0.0, w.x - 0.3), min(1.0, w.x + 0.3), max(0.07, w.y - 0.2), min(1.0, w.y + 0.25)
    return w.x - 0.211, w.x - 0.045, w.y - 0.03, w.y + 0.13


def read_tooltip(lines: list[Line], H: int) -> tuple[str, str]:
    """(name, text): the name is the first row. Every row starts at the tooltip's left edge; anything else in
    the picture (prices, a card behind the tooltip) is left out."""
    if not lines:
        return "", ""
    top = min(lines, key=lambda l: l.center[1])
    starts = [l for l in lines if abs(l.box[0] - top.box[0]) < 0.012 * H]
    rows = [l for l in lines if any(abs(l.center[1] - s.center[1]) < 0.009 * H for s in starts)]
    first = [l for l in rows if l.center[1] - top.center[1] < 0.012 * H]
    return join_text(first, H), join_text([l for l in rows if l not in first], H)
