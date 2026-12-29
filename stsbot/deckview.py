"""Read the whole deck from the deck view (the deck icon, top right) and put the tracked deck right.

The deck view is a card grid that scrolls. Pages overlap and OCR varies a little between them, so pages
are combined by name counts: each name keeps the most copies seen on any one page. The tracked deck is
only replaced when that total matches the deck count on the top bar.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter

from . import context as cx
from .builds import CARD_TIER
from .campfire import GridCard

DECK_ICON = (0.929, 0.035)
KNOWN_NAMES = set(CARD_TIER) | {"Strike", "Defend", "Bash", "Ascender's Bane"}
_BY_LOWER = {n.lower(): n for n in KNOWN_NAMES}


def clean_name(name: str) -> str:
    """OCR slips on card names: "+" read as "t" ("Basht"), and card text read where the name is."""
    name = re.sub(r"\s+", " ", name).strip()
    low = name.lower()
    if low in _BY_LOWER:  # known names regardless of capitals ("Shrug It off")
        return _BY_LOWER[low]
    for tail in ("t", "+"):
        if low.endswith(tail) and low[:-1].strip() in _BY_LOWER:
            return _BY_LOWER[low[:-1].strip()] + "+"
    words = name.split()
    if "," in name or "." in name or len(words) > 4 or (words and words[0][:1].islower()):
        return "Unknown card"  # its name was not readable: count it anyway
    return name


def is_real(name: str) -> bool:
    """Is it a card of the game, letter by letter? Without the card file: one the bot knows by name."""
    base = clean_name(name).rstrip("+")
    c = cx.card(base) if cx.available() else None
    return base in KNOWN_NAMES or c is not None and cx._norm(c["name"]) == cx._norm(base)


def settle_name(name: str, tracked) -> str:
    """The card a name on the grid stands for. "Bloca Wall" is no card, and Blood Wall is in the deck: that one (run 16
    counted three such names as cards of their own). tracked: the names in the tracked deck."""
    name = clean_name(name)
    if name == "Unknown card" or is_real(name):
        return name
    base, plus = name.rstrip("+"), "+" if name.endswith("+") else ""
    near = difflib.get_close_matches(base, sorted({t.rstrip("+") for t in tracked if is_real(t)}), n=1, cutoff=0.75)
    if near:
        return near[0] + plus
    return cx.proper_name(name) if cx.available() else name


def misread(tracked: list[str]) -> list[str]:
    """The names in the tracked deck that are a misread copy of another one in it."""
    return [t for t in tracked if t != "Unknown card" and settle_name(t, tracked) != clean_name(t) and settle_name(t, tracked).rstrip("+")
            in {o.rstrip("+") for o in tracked}]


def same_card(a: str, b: str) -> bool:
    """The same card name, give or take a letter; an upgraded card is not the plain one."""
    a, b = clean_name(a), clean_name(b)
    if "Unknown card" in (a, b) or a.endswith("+") != b.endswith("+"):
        return False
    return a == b or difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.85


def preview_names(lines, W: int, H: int) -> list[str]:
    """The big cards shown once a card is chosen on a "Choose a card to ..." grid: [before, after] for an upgrade
    or an enchantment, [card] for a removal (and where the second is not read), [] while there is only the grid (which stays readable, dimmed,
    behind the cards; its columns are at other places). Positions from pictures of all three."""
    def big(x):
        kind = [l for l in lines if l.text.strip().lower() in ("attack", "skill", "power", "curse", "status")
                and abs(l.center[0] / W - x) < 0.007 and abs(l.center[1] / H - 0.514) < 0.012]
        row = sorted((l for l in lines if abs(l.center[1] / H - 0.331) < 0.009 and abs(l.center[0] / W - x) < 0.06
                      and re.search(r"[A-Za-z]{2}", l.text)), key=lambda l: l.box[0])
        if not kind or not row:
            return ""
        middle = (row[0].box[0] + row[-1].box[0] + row[-1].box[2]) / 2 / W
        return " ".join(l.text.strip() for l in row) if abs(middle - x) < 0.01 else ""

    before, after = big(0.355), big(0.647)
    if before:  # for a transformation the card on the right changes all the time and is often not read
        return [before, after] if after else [before]
    one = big(0.5)
    return [one] if one else []


def merge_pages(pages: list[list[GridCard]], target: int | None = None) -> list[GridCard]:
    """All cards from pages read while scrolling: each name with the most copies seen on one page.
    target: the deck count on screen; extra "Unknown card" entries (an unreadable name standing in for a
    card already counted) are dropped down to it."""
    best: dict[str, list[GridCard]] = {}
    order: list[str] = []
    for page in pages:
        by_name: dict[str, list[GridCard]] = {}
        for c in page:
            c.name = clean_name(c.name)
            # One card read two ways on different pages ("Eastent" and "Fastent"): use the first spelling.
            same = difflib.get_close_matches(c.name, order, n=1, cutoff=0.8)
            if same and c.name not in order and same[0] != "Unknown card":
                c.name = same[0]
            by_name.setdefault(c.name, []).append(c)
        for name, cards in by_name.items():
            if name not in best:
                order.append(name)
            if len(cards) > len(best.get(name, [])):
                best[name] = cards
    cards = [c for name in order for c in best[name]]
    while target is not None and len(cards) > target and any(c.name == "Unknown card" for c in cards):
        cards.remove(next(c for c in cards if c.name == "Unknown card"))
    return cards


def page_names(cards: list[GridCard]) -> Counter:
    return Counter(clean_name(c.name) for c in cards)
