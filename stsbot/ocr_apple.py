"""Mac side of ocr.py: Apple's Vision text recognition.

Vision takes about 0.06 s a picture but skips small text and digits standing alone. So a whole screen is also
read in nine enlarged tiles, and in a fight the card costs, the player's block and the first status stack are
cut out and read again: digits side by side in one row, or behind a drawn "A1", which Vision does read.
Positions are fractions of the screen, measured on saved 2562x1440 screenshots.
"""

from __future__ import annotations

import re

import cv2
import numpy as np

from .ocr import Box, Line

TILES, ZOOM, OVERLAP = 3, 2, 0.1
WHOLE_SCREEN = (1200, 670)  # pictures at least this big are whole screens; smaller ones are crops
BAR = re.compile(r"[^0-9]*(\d{1,3}\s*/\s*\d{1,3})[^0-9]*")  # a health bar's ends are read as "-64/80="
COST_SIZE, SHIELD_SIZE, STACK_SIZE = 28 / 1440, 25 / 1440, 18 / 1440  # digit heights
SHIELD = (0.1874, 0.6965)
STACK_FROM_BAR = (-0.0422, 0.0396)


def pixel_box(x: float, y: float, w: float, h: float, W: int, H: int) -> Box:
    """Vision's box (fractions, measured from the bottom left) as pixels from the top left."""
    x0, y0 = int(np.floor(x * W)), int(np.floor((1 - y - h) * H))
    x1, y1 = int(np.ceil((x + w) * W)), int(np.ceil((1 - y) * H))
    return x0, y0, x1 - x0, y1 - y0


def vision(img: np.ndarray) -> list[Line]:
    """Every text line Apple's Vision finds, in the image's pixels."""
    import objc
    import Vision

    H, W = img.shape[:2]
    out: list[Line] = []
    with objc.autorelease_pool():  # without it a program with no run loop never frees the pictures
        data = cv2.imencode(".bmp", img)[1].tobytes()
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(["en-US"])
        request.setUsesLanguageCorrection_(False)  # card names and numbers are not ordinary English
        request.setMinimumTextHeight_(0.0)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Apple's text recognition failed: {error}")
        for found in request.results() or []:
            best = found.topCandidates_(1)
            if not best:
                continue
            b = found.boundingBox()
            out.append(Line(str(best[0].string()).strip(),
                            pixel_box(b.origin.x, b.origin.y, b.size.width, b.size.height, W, H),
                            float(best[0].confidence())))
    return [l for l in out if l.text]


# ---------- the whole screen in enlarged tiles
def covered(a: Box, b: Box) -> bool:
    """Do two boxes overlap by more than half of the smaller one (the same text found twice)?"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    common = max(0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0, min(ay + ah, by + bh) - max(ay, by))
    return common > 0.5 * max(1, min(aw * ah, bw * bh))


def tiled(img: np.ndarray) -> list[Line]:
    H, W = img.shape[:2]
    out = vision(img)
    w, h = W / (TILES - (TILES - 1) * OVERLAP), H / (TILES - (TILES - 1) * OVERLAP)
    edge = 3  # pixels: text this close to a tile's inner edge is probably cut off; the next tile has it whole
    for j in range(TILES):
        for i in range(TILES):
            x0, y0 = int(i * w * (1 - OVERLAP)), int(j * h * (1 - OVERLAP))
            x1, y1 = min(W, int(x0 + w + 1)), min(H, int(y0 + h + 1))
            tile = cv2.resize(img[y0:y1, x0:x1], None, fx=ZOOM, fy=ZOOM, interpolation=cv2.INTER_CUBIC)
            for l in vision(tile):
                x, y, a, b = (v / ZOOM for v in l.box)
                if ((x < edge and x0) or (y < edge and y0) or (x + a > x1 - x0 - edge and x1 < W)
                        or (y + b > y1 - y0 - edge and y1 < H)):
                    continue
                box = (round(x + x0), round(y + y0), round(a), round(b))
                if not any(covered(box, o.box) for o in out):
                    out.append(Line(l.text, box, l.confidence))
    return out


# ---------- single digits in a fight
def cell(img: np.ndarray, fx: float, fy: float, size: float, f: float = 1.5) -> np.ndarray:
    """A square around a digit, `f` times its height (`size`, a fraction of the picture's), enlarged."""
    H, W = img.shape[:2]
    r = f * size * H / 2
    c = img[max(0, round(fy * H - r)):round(fy * H + r), max(0, round(fx * W - r)):round(fx * W + r)]
    return cv2.resize(c, (round(100 * f),) * 2, interpolation=cv2.INTER_CUBIC)


def _text(img: np.ndarray) -> str:
    return re.sub(r"\s", "", "".join(l.text for l in sorted(vision(img), key=lambda l: l.box[0])))


def read_row(cells: list[np.ndarray]) -> str | None:
    """One digit (or X) per cell, or None unless there is exactly one for each."""
    row = np.hstack(cells)
    background = tuple(int(v) for v in np.median(row.reshape(-1, 3), axis=0))
    t = _text(cv2.copyMakeBorder(row, 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=background)).upper()
    return t if len(t) == len(cells) and re.fullmatch(r"[0-9X]+", t) else None


def read_one(c: np.ndarray) -> str:
    """The digit in one cell, or "" if there is none."""
    h, w = c.shape[:2]
    canvas = np.full((h + 80, w + 295, 3), 255, np.uint8)
    cv2.putText(canvas, "A1", (30, canvas.shape[0] // 2 + 48), cv2.FONT_HERSHEY_SIMPLEX, 4.6, (0, 0, 0), 12, cv2.LINE_AA)
    canvas[40:40 + h, 215:215 + w] = c
    m = re.fullmatch(r"A1(\d)", _text(canvas))
    return m[1] if m else ""


def cost_point(fx: float, fy: float) -> tuple[float, float]:
    """Where a card's cost is, from its name's center (the hand is a fan, so cards further right tilt more)."""
    return fx - 0.0555, fy - 0.0111 - 0.0747 * (fx - 0.5)


def fight_digits(img: np.ndarray, lines: list[Line]) -> list[Line]:
    """`lines` with the single digits of a fight added; unchanged on other screens."""
    from .screen import FRAC, is_card_name

    H, W = img.shape[:2]
    at = [(l, l.center[0] / W, l.center[1] / H) for l in lines]
    if not any(FRAC.match(l.text) and fx < 0.14 and 0.74 < fy < 0.88 for l, fx, fy in at):  # no energy: no fight
        return lines
    out = list(lines)

    def near(fx, fy, r=0.012):
        return [l for l in out if re.fullmatch(r"\d{1,3}", l.text)
                and abs(l.center[0] / W - fx) < r and abs(l.center[1] / H - fy) < r * 1.8]

    def add(text, fx, fy, size):
        s = round(size * H)
        out.append(Line(text, (round(fx * W - s / 2), round(fy * H - s / 2), s, s), 1.0))

    points = sorted(cost_point(fx, fy) for l, fx, fy in at if is_card_name(l.text.strip(), fx, fy))
    if points:
        got = None
        for f, dx in ((1.5, 0), (1.3, 0), (1.5, -3 / 2560)):
            got = read_row([cell(img, x + dx, y, COST_SIZE, f) for x, y in points])
            if got:
                break
        for k, (x, y) in enumerate(points):
            if got:  # surer than what the tiles gave
                for l in near(x, y):
                    out.remove(l)
            elif near(x, y):
                continue
            digit = got[k] if got else read_one(cell(img, x, y, COST_SIZE))
            if digit.isdigit():
                add(digit, x, y, COST_SIZE)

    spots = [(*SHIELD, SHIELD_SIZE)]
    spots += [(fx + STACK_FROM_BAR[0], fy + STACK_FROM_BAR[1], STACK_SIZE) for l, fx, fy in at
              if FRAC.match(l.text) and 0.55 < fy < 0.72]
    for x, y, size in spots:
        if 0.02 < x < 0.98 and not near(x, y):
            digit = read_one(cell(img, x, y, size))
            if digit:
                add(digit, x, y, size)
    return out


def read_screen(img: np.ndarray) -> list[Line]:
    H, W = img.shape[:2]
    whole = W >= WHOLE_SCREEN[0] and H >= WHOLE_SCREEN[1]
    lines = tiled(img) if whole else vision(img)
    for l in lines:
        m = BAR.fullmatch(l.text)
        if m:
            l.text = m[1]
    return fight_digits(img, lines) if whole else lines
