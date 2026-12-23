"""Mac side of ocr.py: a second look for the small numbers of a fight.

The Mac's text detector leaves out most digits standing alone, but its recognizer reads them well when shown
where to look. So small crops are read at the places where the game draws card costs, block, status stacks
and enemy intents, measured from what the normal read did find (card names, health numbers) and from the
colours of the health bars. Measured on 24 saved fights (tests/test_fights.py).

Places and sizes are fractions of the screen. The game zooms out in some fights: ZOOMS.
"""

from __future__ import annotations

import re

import cv2
import numpy as np

from .ocr import Line

HP = re.compile(r"^(\d{1,3})\s*/\s*(\d{1,3})\D?$")
NUM = re.compile(r"^\d{1,3}$")
INTENT = re.compile(r"^\d{1,3}(x\d{1,2})?$")
NAME = re.compile(r"^[A-Za-z][A-Za-z' !\-]{2,}(?:\+\d{0,2})?$")
ZOOMS = (1.0, 0.9, 0.85)
FAR = 0.75  # Crusher and Rocket (run 21): looked at only where the player's bar is this short, as each zoom costs time
SURE = 0.93  # real digits score above this, empty spots below it (status stacks are checked twice)
LIKELY = 0.85  # enough for a shield's number if a shorter reading is a part of it
AMID = (0.5, 0.68)  # the player between Crusher and Rocket
STACK_STEP = 0.0252  # from one status icon to the next


def _light(c: np.ndarray) -> np.ndarray:
    """The brightest channel, stretched: white, red and yellow digits all come out light."""
    m = c.max(2).astype(np.float32)
    lo, hi = np.percentile(m, (2, 99.5))
    return cv2.merge([np.clip((m - lo) / max(hi - lo, 12) * 255, 0, 255).astype(np.uint8)] * 3)


def _bar_runs(img, cx: float, cy: float, half: float) -> list[tuple[float, float, bool]]:
    """Runs (left, right, is blue) of a health bar's red or blue at the height of its numbers."""
    H, W = img.shape[:2]
    r = max(2, int(0.0035 * H))
    x0, x1 = max(0, int((cx - half) * W)), min(W, int((cx + half) * W))

    def colour(y):
        h, s, v = [np.median(p, axis=0) for p in cv2.split(cv2.cvtColor(img[y - r:y + r + 1, x0:x1], cv2.COLOR_BGR2HSV))]
        ok = (s > 110) & (v > 25)
        return ok & ((h < 9) | (h > 170)), ok & (h > 98) & (h < 118)

    y, d = int(cy * H), int(0.016 * H)
    red, blue = colour(y)
    above, below = colour(y - d), colour(y + d)
    glow = (above[0] | above[1]) & (below[0] | below[1])  # a glow is coloured above and below the bar too
    m = ((red | blue) & ~glow).astype(np.uint8)
    m = cv2.morphologyEx(m[None], cv2.MORPH_CLOSE, np.ones((1, max(3, int(0.0035 * W))), np.uint8))[0]
    return [((x0 + a) / W, (x0 + b) / W, bool(blue[a:b].sum() > red[a:b].sum()))
            for a, b in np.flatnonzero(np.diff(np.r_[0, m, 0])).reshape(-1, 2) if b - a > 0.003 * W]


def _intent_icons(img, cx: float, cy: float) -> list[tuple[float, float]]:
    """Centers of what may be an intent icon above an enemy (red weapon or purple card), largest first."""
    H, W = img.shape[:2]
    x0, x1 = int(max(0, cx - 0.07) * W), int(min(1, cx + 0.07) * W)
    y0, y1 = int(0.13 * H), int((cy - 0.09) * H)
    h, s, v = cv2.split(cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV))
    found = []
    for mask in (((h > 171) | (h < 5)) & (s > 125) & (v > 45), (h > 120) & (h < 142) & (s > 75) & (v > 35)):
        stats = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)[2]
        for a, b, w, g, n in stats[1:]:
            if 0.006 < w / W < 0.03 and 0.010 < g / H < 0.045 and n > 2.5e-5 * W * H:
                found.append((n, (x0 + a + w / 2) / W, (y0 + b + g / 2) / H))
    return [(x, y) for _, x, y in sorted(found, reverse=True)[:6]]


def in_fight(img, lines: list[Line]) -> bool:
    """Is the energy count (3/3, lower left) on screen?"""
    H, W = img.shape[:2]
    return any(HP.match(l.text) and l.center[0] / W < 0.14 and 0.74 < l.center[1] / H < 0.88 for l in lines)


def add_numbers(recognize, img: np.ndarray, lines: list[Line]) -> list[Line]:
    """`lines` (the normal read) with the missing numbers added; unchanged outside fights.
    recognize(crops) gives (text, confidence) for each crop."""
    if not in_fight(img, lines):
        return lines
    H, W = img.shape[:2]
    ask = []  # (kind, key, x, y, w, h, crop)

    def at(l):
        return l.center[0] / W, l.center[1] / H

    def cut(x, y, w, h):
        return img[max(0, round((y - h / 2) * H)):round((y + h / 2) * H),
                   max(0, round((x - w / 2) * W)):round((x + w / 2) * W)]

    def brightness(c):
        return float(np.percentile(c.max(2), 99)) if c.size else 0.0

    def want(kind, key, x, y, w, h, bright=0.0):
        c = cut(x, y, w, h)
        if c.shape[0] > 8 and c.shape[1] > 5 and brightness(c) >= bright:
            ask.append((kind, key, x, y, w, h, _light(c) if kind in ("cost", "stack") else c))

    def read(crops):
        return [(t.strip().lower().replace("×", "x"), float(c)) for t, c in recognize(crops)] if crops else []

    top = next((m for m in (HP.match(l.text) for l in lines if at(l)[1] < 0.06 and at(l)[0] < 0.2) if m), None)
    mine = None  # the player's bar: the same HP as in the top bar; not always the leftmost (Crusher)
    bars = []  # x, y, share of health left, text width, how bright a number here must be
    for l in lines:
        x, y = at(l)
        m = HP.match(l.text)
        if m and 0.55 < y < 0.78:
            l.text = f"{m[1]}/{m[2]}"
            tw = l.box[2] / W
            bars.append((x, y, int(m[1]) / max(1, int(m[2])), tw, 0.75 * brightness(cut(x, y, tw, 0.02))))
            if top and mine is None and (m[1], m[2]) == (top[1], top[2]):
                mine = bars[-1]
        if 0.76 < y < 0.93 and 0.18 < x < 0.84 and NAME.match(l.text):
            # The cost gem, turned with the card. d: the next card may cover the end of the name.
            for d in (0, 0.005, 0.010):
                want("cost", (x, y), x + d - 0.0555, y - 0.0111 - 0.0747 * (x + d - 0.5), 0.012, 0.026)
    bars.sort()
    own = mine or (bars[0] if bars and 0.21 < bars[0][0] < 0.45 else None)
    if own:
        bars.remove(own)
    elif bars and bars[0][0] <= 0.21:  # Crusher stands left, and the HP beside the blue bar was not read: as in read_combat
        cx, cy = AMID
        own = (cx, cy, 0, 0.024, 0.75 * brightness(cut(cx, cy, 0.024, 0.02)))
    guess = 1.0  # the zoom, from the width of the player's bar
    if own:
        cx, cy, _, tw, bright = own
        guess = max([max(cx - a, b - cx) for a, b, _ in _bar_runs(img, cx, cy, 0.066)], default=0.0587) / 0.0587
    zooms = (*ZOOMS, FAR) if guess < 0.8 else ZOOMS
    if own:
        for z in zooms:
            for w in (0.014, 0.022):  # one digit, or two (10 was missed)
                want("block", z, cx - 0.063 * z, cy - 0.001, w * z, 0.026 * z, bright)
            for i in range(6):
                want("stack", z, cx + (STACK_STEP * i - 0.0432) * z, cy + 0.0401 * z, 0.0105 * z, 0.021 * z, bright)
    for cx, cy, hp, tw, bright in bars:
        best = None  # the run of colour that is this enemy's bar
        for a, b, blue in _bar_runs(img, cx, cy, 0.25):
            text_left = cx - tw / 2
            end = min(a + 2 * (cx - a) * hp, text_left) if hp < 0.5 else text_left
            d = abs(min(b, text_left) - end)
            if a < cx - 0.03 and d < 0.02 and (best is None or d < best[0] - 0.004):
                best = (d, a, blue)
        for z in zooms:
            left = best[1] - 0.0064 * z * best[2] if best else cx - 0.061 * z  # a shield covers the bar's left end
            if best and best[2]:
                for w in (0.014, 0.022):
                    want("block", z, left + 0.002 * z, cy - 0.001, w * z, 0.026 * z, bright)
            for i in range(6):
                x = (0.022 + STACK_STEP * i) * z
                if x < 2 * (cx - left) + 0.03:
                    want("stack", z, left + x, cy + 0.0401 * z, 0.0105 * z, 0.021 * z, bright)
        if any(INTENT.match(l.text.lower()) and abs(at(l)[0] - cx) < 0.07 and 0.12 < at(l)[1] < cy - 0.08 for l in lines):
            continue  # its intent was read already
        for ix, iy in _intent_icons(img, cx, cy):
            for dx, w in ((-0.0108, 0.013), (-0.0068, 0.021)):  # one digit, or more
                for dy in (0.0145, 0.0185):
                    want("intent", round(cx, 4), ix + dx, iy + dy, w, 0.024)

    hits, shields = {}, []
    for (kind, key, x, y, w, h, _), (t, c) in zip(ask, read([a[-1] for a in ask])):
        if kind == "block" and c >= LIKELY and NUM.match(t) and not t.startswith("0"):
            shields.append((t, x, y, w, h, c))
        if c < SURE or not (INTENT if kind == "intent" else NUM).match(t):
            continue
        if kind == "block" and t.startswith("0"):
            continue  # no shield is drawn at 0 block
        k = (kind, key) if kind in ("cost", "intent") else (kind, key, round(x, 3), round(y, 3))
        score = c + 0.02 * len(t)
        if k not in hits or score > hits[k][0]:
            hits[k] = [score, t, x, y, w, h]

    # Stacks are the least sure: the crop as it is must agree, and a wider one tells 10 from 0.
    stacks = [k for k in hits if k[0] == "stack"]
    crops = []
    for k in stacks:
        _, _, x, y, w, h = hits[k]
        crops += [cut(x, y, w, h), _light(cut(x - 0.3 * w, y, 1.3 * w, h))]
    again = read(crops)
    for i, k in enumerate(stacks):
        plain, (wide, c) = again[2 * i][0], again[2 * i + 1]
        t = hits[k][1]
        if not plain.endswith(t):
            del hits[k]
        elif NUM.match(wide) and len(wide) == len(t) + 1 and wide.endswith(t) and c > 0.95:
            hits[k][1] = wide
        elif t == "0":
            del hits[k]

    # The zoom that yields the most numbers is the real one.
    def votes(z):
        return sum(v[0] for k, v in hits.items() if k[0] in ("block", "stack") and k[1] == z) - 2 * abs(z - guess)

    zoom = max(zooms, key=votes)
    # A crop too narrow for the shield's number cuts it, and what is left looks surer than the whole: 32 was a sure 2 and an
    # unsure 32, at one zoom or another (run 16). So a longer number counts if a shorter reading is a part of it.
    for t, x, y, w, h, c in sorted(shields, key=lambda s: (len(s[0]), s[5])):
        if not any(len(o[0]) < len(t) and o[0] in t and abs(o[1] - x) < 0.012 and abs(o[2] - y) < 0.02 for o in shields):
            continue
        near = [k for k, v in hits.items() if k[0] == "block" and abs(v[2] - x) < 0.012 and abs(v[3] - y) < 0.02]
        if any(len(hits[k][1]) >= len(t) and t not in hits[k][1] and hits[k][0] > c + 0.02 * len(t) for k in near):
            continue  # another number as long is surer
        for k in near:
            del hits[k]
        hits["block", zoom, round(x, 3), round(y, 3)] = [c, t, x, y, w, h]
    # A shield whose crop cut a digit off, first or last: the whole picture's number stays (against Crusher 32 became 3).
    for k in [k for k in hits if k[0] == "block"]:
        _, n, x, y, w, h = hits[k]
        if any(NUM.match(l.text) and len(l.text) > len(n) and n in l.text
               and abs(at(l)[0] - x) < 0.012 and abs(at(l)[1] - y) < 0.02 for l in lines):
            del hits[k]
    new = [Line(t, (int((x - w / 2) * W), int((y - h / 2) * H), int(w * W), int(h * H)), min(1.0, score))
           for k, (score, t, x, y, w, h) in hits.items() if k[0] in ("cost", "intent") or k[1] == zoom]

    def replaced(l):
        return INTENT.match(l.text.lower()) and any(
            abs(at(l)[0] - at(n)[0]) < 0.012 and abs(at(l)[1] - at(n)[1]) < 0.02 for n in new)

    return [l for l in lines if not replaced(l)] + new
