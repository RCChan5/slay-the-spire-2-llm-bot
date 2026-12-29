"""Status icons (Vulnerable, Weak, Strength, ...) under the health bars.

Each status shows as a small icon with its stack count. The first time an icon is seen, the bot hovers
it and reads the name from the tooltip, then keeps a picture of the icon in data/status_icons/. Later
the icon is recognized from that picture alone, without hovering.
"""

from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "data" / "status_icons"

KNOWN = ["Vulnerable", "Weak", "Strength", "Dexterity", "Frail", "Artifact", "Ritual", "Thorns", "Metallicize",
         "Plated Armor", "Poison", "Regen", "Intangible", "Barricade", "Shrink", "Shrunk", "Enrage", "Curl Up",
         "Angry", "Sharp Hide", "Spore Cloud", "Slow", "Constrict", "Entangled", "No Draw", "Hex", "Rage",
         "Slippery", "Hard to Kill", "Hardened Shell", "Vigor", "Tender", "Personal Hive",
         "Speed Potion", "Flex Potion",
         # Powers of the player's cards. Their texts name other statuses ("gain 1 Strength").
         "Rupture", "Demon Form", "Feel No Pain", "Dark Embrace", "Corruption", "Juggernaut", "Flame Barrier",
         "Crimson Mantle", "Aggression", "Hellraiser", "Juggling", "Inferno", "Pyre", "Stampede", "Unmovable",
         "Vicious", "Cruelty", "Plating",
         "Plow",
         # Given to the player by monsters; most of them are missing in the monster list.
         "Tainted", "Mind Rot", "Sloth", "Disintegration", "Tangled", "No Block", "Vital Spark", "Skittish", "Smoggy"]

# Only the player's cards give these. An enemy's icon that looks like one is another power (Soul Fysh's Intangible, run 23).
PLAYERS = frozenset(("Rupture", "Demon Form", "Feel No Pain", "Dark Embrace", "Corruption", "Juggernaut", "Flame Barrier",
                     "Crimson Mantle", "Aggression", "Hellraiser", "Juggling", "Inferno", "Pyre", "Stampede", "Unmovable",
                     "Vicious", "Cruelty", "Barricade", "Rage"))

# On enemies only The Forgotten's Dexterity is real. Soul Fysh's Intangible passed for it in turns 5, 10 and 15, and attacks were
# wasted on it (2026-12-29).
NOT_FOES = PLAYERS | {"Dexterity"}

# Reptile Trinket, Setup Strike, shackles: an icon beside the one of Strength, which already has the amount in it. Named
# Strength as well it counted twice, and on an enemy as a gain instead of a loss.
PASSING = re.compile(r"\b(gain|lose)s?\s*(?:\d+\s*)?(Strength|Dexterity)\s*until", re.I)

# Icon position relative to its stack number, and sizes, as fractions of the window.
ICON_DX, ICON_DY = -0.009, -0.012
HALF_W, HALF_H = 0.009, 0.013  # the saved picture
PAD_W, PAD_H = 0.008, 0.012  # extra room when searching for it


def icon_center(dx: float, dy: float) -> tuple[float, float]:
    return dx + ICON_DX, dy + ICON_DY


def _crop(img: np.ndarray, cx: float, cy: float, hw: float, hh: float) -> np.ndarray:
    H, W = img.shape[:2]
    x0, x1 = int(max(0, (cx - hw) * W)), int(min(W, (cx + hw) * W))
    y0, y1 = int(max(0, (cy - hh) * H)), int(min(H, (cy + hh) * H))
    return img[y0:y1, x0:x1]


def name_from_tooltip(text: str, more: list[str] = ()) -> str | None:
    """The status a tooltip is about: the first name in it that is not an amount in its description ("gain 1
    Strength" in the text of Rupture once made Rupture's icon count as Strength). more: other names it may be."""
    found = []
    for k in {*KNOWN, *more}:
        for m in re.finditer(rf"\b{re.escape(k)}\b", text, re.I):
            # A bare number before it is fine: an intent beside the tooltip reads as "1x3 Hard to Kill Reduce ...".
            if not re.search(r"\b(gains?|loses?|apply|applies|and|your|additional|more|of|all)\s*(\d+\s*)?$",
                             text[:m.start()], re.I):
                found.append((m.start(), -len(k), k))
                break
    name = min(found)[2] if found else None
    if name in (None, "Strength", "Dexterity") and (m := PASSING.search(text)):
        return f"Temporary {m[2].capitalize()}" + (" Down" if m[1].lower() == "lose" else "")
    return name


class StatusBook:
    def __init__(self):
        self.icons: dict[str, list[np.ndarray]] = {}
        self.resized: dict = {}  # saved pictures from a window of another size, at this one's
        self.unknown: list[np.ndarray] = []  # icons with no name this fight (cleared between fights)
        if ICONS.exists():
            for p in ICONS.glob("*.png"):
                name = p.stem.split("__")[0].replace("_", " ")
                img = cv2.imread(str(p))
                if img is not None:
                    self.icons.setdefault(name, []).append(img)

    def identify(self, img: np.ndarray, dx: float, dy: float, min_score: float = 0.8, but: frozenset = frozenset()) -> str | None:
        """The status whose saved icon best matches the icon beside the stack number at (dx, dy). but: none of these."""
        cx, cy = icon_center(dx, dy)
        window = _crop(img, cx, cy, HALF_W + PAD_W, HALF_H + PAD_H)
        best, best_s = None, min_score
        usual = round(2 * HALF_W * img.shape[1]), round(2 * HALF_H * img.shape[0])
        for name, temps in self.icons.items():
            if name in but:
                continue
            for t in temps:
                t = self.sized(t, usual)
                if t.shape[0] > window.shape[0] or t.shape[1] > window.shape[1]:
                    t = cv2.resize(t, (min(t.shape[1], window.shape[1]), min(t.shape[0], window.shape[0])))
                s = float(cv2.matchTemplate(window, t, cv2.TM_CCOEFF_NORMED).max())
                if s > best_s:
                    best, best_s = name, s
        return best

    def sized(self, pic: np.ndarray, usual: tuple[int, int]) -> np.ndarray:
        """The saved picture at the size (width, height) an icon has in this window: 48 of 208 came from a larger window and
        could not match, so that a Hardened Shell passed for something else (run 23)."""
        if abs(pic.shape[1] - usual[0]) <= 2 and abs(pic.shape[0] - usual[1]) <= 2:
            return pic
        key = id(pic), usual
        if key not in self.resized:
            self.resized[key] = cv2.resize(pic, usual, interpolation=cv2.INTER_AREA)
        return self.resized[key]

    def mark_unknown(self, img: np.ndarray, dx: float, dy: float):
        """An icon whose tooltip gave no name (a teammate's power in multiplayer, say): remembered for this
        fight so it is not hovered again after every card."""
        cx, cy = icon_center(dx, dy)
        self.unknown.append(_crop(img, cx, cy, HALF_W, HALF_H))

    def is_unknown(self, img: np.ndarray, dx: float, dy: float, min_score: float = 0.8) -> bool:
        if not self.unknown:
            return False
        cx, cy = icon_center(dx, dy)
        window = _crop(img, cx, cy, HALF_W + PAD_W, HALF_H + PAD_H)
        for t in self.unknown:
            if t.size == 0 or t.shape[0] > window.shape[0] or t.shape[1] > window.shape[1]:
                continue
            if float(cv2.matchTemplate(window, t, cv2.TM_CCOEFF_NORMED).max()) > min_score:
                return True
        return False

    def learn(self, name: str, img: np.ndarray, dx: float, dy: float):
        cx, cy = icon_center(dx, dy)
        pic = _crop(img, cx, cy, HALF_W, HALF_H)
        ICONS.mkdir(parents=True, exist_ok=True)
        stem, n = name.replace(" ", "_"), len(self.icons.get(name, []))
        while (ICONS / f"{stem}__{n}.png").exists():  # a wrong one may have been taken out in between
            n += 1
        cv2.imwrite(str(ICONS / f"{stem}__{n}.png"), pic)
        self.icons.setdefault(name, []).append(pic)


def red_icon(img: np.ndarray, nx: float, ny: float) -> bool:
    """Is the intent icon next to this number red (an attack)? Used when hovering is not allowed."""
    region = _crop(img, nx + 0.018, ny - 0.015, 0.016, 0.02).astype(np.int32)
    if region.size == 0:
        return False
    b, g, r = region[..., 0], region[..., 1], region[..., 2]
    red = (r > 150) & (r > g + 60) & (r > b + 60)
    return float(red.mean()) > 0.08
