"""Read the small numbers of a fight by comparing shapes, without a reading model. Only shadow.py uses it so far.

The game draws every number in one font with a flat fill (cream, salmon or green) inside an outline whose colour
belongs to the kind of number. So the pixels of a number are found by their colour, cut into single shapes, and each
shape is compared with stored pictures of the digits (digits.npz). A number is only given when every shape is sure,
nothing else that could be a digit stands beside it, and size, spacing and outline fit its kind. Otherwise its text is
None: "not sure".

Known gap: when something hides the whole first or last digit and ends just between two digits, the rest can still look
like a whole number (32/80 as 32/8). In saved fights that never happened; check a health number against the last one.

read(img, kind, x, y) reads one place; find(img) finds the places too. Places are fractions of the screen.
Only cv2 and numpy. Measured on saved fights: tests/fights.json and tests/fights_mac.json.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

CREAM, SALMON, GREEN = (226, 246, 255), (85, 85, 255), (0, 255, 127)  # BGR
SHIELDED = (69, 48, 27)  # the outline of a health number while there is block
SIZE = 24  # stored digits are SIZE x SIZE
UP = 4  # crops are enlarged this much before they are cut
REF = 1050  # all pixel sizes below are for a screen this high
SURE, MARGIN = 0.90, 0.04  # least likeness of a shape, and least lead over the next best digit
LEAN = 43  # degrees a card leans per screen width from the middle
DIM = 64 / 255  # how bright a fight is drawn behind a card choice
FRAC = re.compile(r"^\d{1,3}/\d{1,3}$")
NUM = re.compile(r"^(0|[1-9]\d{0,2})$")
HIT = re.compile(r"^[1-9]\d{0,2}(x[1-9]\d?)?$")


@dataclass
class Kind:
    low: float  # digit height in pixels
    high: float
    inks: tuple  # (fill, outline); outline None: any dark one
    form: re.Pattern
    w: float  # half the crop's width and height
    h: float
    flank: float = 0.0  # least whole share of the outline at both ends


KINDS = {
    "energy": Kind(23, 30, ((CREAM, (18, 18, 128)), (SALMON, (23, 23, 80))), FRAC, 56, 25),
    "hp": Kind(11.5, 19, ((CREAM, (0, 0, 144)), (CREAM, SHIELDED)), FRAC, 62, 16, 0.84),
    "block": Kind(11.5, 19, ((CREAM, (107, 85, 12)),), NUM, 26, 16, 0.72),
    "cost": Kind(15, 24, ((CREAM, (32, 32, 128)), (CREAM, (37, 102, 27)), (CREAM, (64, 84, 92)),
                         (SALMON, (23, 23, 80)), (GREEN, (35, 89, 32))), NUM, 18, 20),
    "stack": Kind(8.5, 15, ((CREAM, (21, 26, 31)), (SALMON, (21, 26, 31))), NUM, 24, 12),
    "intent": Kind(11, 19, ((CREAM, None),), HIT, 44, 16),
}


@dataclass
class Shape:
    x: float  # left, in pixels of the crop
    y: float
    w: float
    h: float
    pic: np.ndarray  # SIZE x SIZE, zero mean and length one


@dataclass
class Number:
    kind: str
    text: str | None  # None: something is there, but it is not sure what
    x: float  # its middle
    y: float
    why: str = ""  # why it is not sure
    height: float = 0.0  # of its digits, in pixels at REF
    ring: tuple = ()  # the outline's colour
    row: list = field(default_factory=list, repr=False)
    like: float = 0.0  # the weakest likeness among its shapes


def _cover(crop: np.ndarray, fill, outline, light: float) -> np.ndarray:
    """How much of each pixel is the fill, 0 to 1. Its edge pixels are mixtures of fill and outline: a colour that is
    neither of them nor between them (an icon, a card, a shield) counts as nothing."""
    p = crop.astype(np.float32)
    f = np.array(fill, np.float32) * light
    if outline is None:  # not known: only dark
        return np.clip(1 - np.abs(p - f).max(2) / (0.55 * 255 * light), 0, 1)
    o = np.array(outline, np.float32) * light
    v = f - o
    t = np.clip((p - o) @ v / float(v @ v), 0, 1)
    off = np.abs(p - o - t[..., None] * v).max(2)
    return t * np.clip(2 - off / (3 + 6 * light), 0, 1)


def _norm(part: np.ndarray) -> np.ndarray:
    """A shape at the stored size: as high as fits, its width in proportion, in the middle."""
    h, w = part.shape
    p = cv2.resize(part, (max(1, min(SIZE, round(w * (SIZE - 2) / h))), SIZE - 2), interpolation=cv2.INTER_AREA)
    out = np.zeros((SIZE, SIZE), np.float32)
    x = (SIZE - p.shape[1]) // 2
    out[1:SIZE - 1, x:x + p.shape[1]] = p
    out -= out.mean()
    return out / max(1e-6, float(np.linalg.norm(out)))


def _shapes(cover: np.ndarray, low: float, high: float, cut: float) -> tuple[list[Shape], list[tuple]]:
    """The separate shapes in a crop that are as high as a digit or an x, and the boxes of all others."""
    big = cv2.resize(cover, None, fx=UP, fy=UP, interpolation=cv2.INTER_CUBIC)
    n, lab, st, _ = cv2.connectedComponentsWithStats((big > cut).astype(np.uint8), connectivity=8)
    good, rest = [], []
    for i in range(1, n):
        x, y, w, h, a = (int(v) for v in st[i])
        if a < 2 * UP * UP:
            continue
        box = (x / UP, y / UP, w / UP, h / UP)
        edge = x == 0 or y == 0 or x + w == big.shape[1] or y + h == big.shape[0]
        if edge or not 0.6 * low <= h / UP <= 1.2 * high or w > 1.1 * h:
            rest.append(box)
            continue
        part = np.where(lab[y:y + h, x:x + w] == i, big[y:y + h, x:x + w], 0).astype(np.float32)
        good.append(Shape(*box, _norm(np.clip(part, 0, 1))))
    return good, rest


_known: tuple[np.ndarray, np.ndarray] | None = None


def _load():
    global _known
    if _known is None:
        d = np.load(Path(__file__).with_name("digits.npz"))
        p = d["pics"].astype(np.float32).reshape(len(d["pics"]), -1)
        p -= p.mean(1, keepdims=True)
        _known = p / np.linalg.norm(p, axis=1, keepdims=True), d["chars"]
    return _known


def name(pic: np.ndarray) -> tuple[str, float, float]:
    """The best character for a shape, its likeness, and its lead over the best other character."""
    pics, chars = _load()
    like = pics @ pic.ravel()
    i = int(like.argmax())
    other = like[chars != chars[i]]
    return str(chars[i]), float(like[i]), float(like[i] - (other.max() if len(other) else 0))


def _line(shapes: list[Shape], x: float, y: float) -> list[Shape]:
    """The shapes that stand in one line with the one nearest to a place, left to right."""
    if not shapes:
        return []
    seed = min(shapes, key=lambda s: abs(s.x + s.w / 2 - x) + 2 * abs(s.y + s.h / 2 - y))
    row, left = [seed], [s for s in shapes if s is not seed]
    while True:
        a, b, high = min(s.x for s in row), max(s.x + s.w for s in row), max(s.h for s in row)
        near = next((s for s in left if max(s.x - b, a - s.x - s.w) < 0.4 * high
                     and abs(s.y + s.h - seed.y - seed.h) < 0.35 * high), None)
        if near is None:
            return sorted(row, key=lambda s: s.x)
        row.append(near)
        left = [s for s in left if s is not near]


def _ring(crop: np.ndarray, cover: np.ndarray, row: list[Shape], outline, light: float) -> float:
    """How much of the edge around a line of shapes has the outline's colour."""
    x0, x1 = max(0, int(row[0].x) - 1), int(row[-1].x + row[-1].w) + 2
    y0, y1 = max(0, int(min(s.y for s in row)) - 1), int(max(s.y + s.h for s in row)) + 2
    c = cover[y0:y1, x0:x1]
    p = crop[y0:y1, x0:x1][(cv2.dilate((c > 0.5).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0) & (c < 0.1)]
    if not len(p):
        return 0.0
    if outline is None:
        return float((p.max(1) < 110 * light).mean())
    return float((np.abs(p.astype(np.float32) - np.array(outline, np.float32) * light).max(1) < 6 + 8 * light).mean())


def _flank(crop: np.ndarray, cover: np.ndarray, row: list[Shape], outline, light: float) -> float:
    """How whole the outline is on the outer side of the first and the last shape: less when something covers a digit
    there. The worse side counts."""
    ok = np.abs(crop.astype(np.float32) - np.array(outline, np.float32) * light).max(2) < 6 + 8 * light
    worst = 1.0
    for s, way in ((row[0], -1), (row[-1], 1)):
        x0, x1, hits = int(s.x), min(cover.shape[1], int(np.ceil(s.x + s.w)) + 1), []
        for y in range(int(s.y) + 1, min(cover.shape[0], int(np.ceil(s.y + s.h)))):
            xs = np.flatnonzero(cover[y, x0:x1] > 0.5)
            if len(xs):
                e = x0 + int(xs[0] if way < 0 else xs[-1])
                a, b = sorted((e + 2 * way, e + 3 * way))
                if a >= 0 and b < cover.shape[1]:
                    hits.append(ok[y, a] or ok[y, b])
        worst = min(worst, float(np.mean(hits)) if hits else 0.0)
    return worst


def _judge(kind: str, crop, cover, outline, light: float, cx: float, cy: float, cut: float) -> Number:
    k = KINDS[kind]
    shapes, rest = _shapes(cover, k.low, k.high, cut)
    row = _line(shapes, cx, cy)
    if not row:
        return Number(kind, None, cx, cy, "nothing there")
    tall = max(s.h for s in row)
    n = Number(kind, None, (row[0].x + row[-1].x + row[-1].w) / 2, row[0].y + row[0].h / 2, "", tall, (), row)
    share = _ring(crop, cover, row, outline, light)
    if share >= 0.35:
        n.ring = outline or (0, 0, 0)
    if share < 0.35:
        n.why = f"outline {share:.2f}"
    elif not k.low <= tall <= k.high:
        n.why = f"height {tall:.1f}"
    else:
        text, n.like = "", min(name(s.pic)[1] for s in row)
        for s in row:
            c, like, lead = name(s.pic)
            if like < SURE or lead < MARGIN:
                n.why = f"unsure {c} {like:.2f} {lead:.2f}"
                return n
            # in 7x3 the x is little more than half as high, and the 3 is a bit smaller than the 7
            least, most = (0.5, 0.75) if c == "x" else (0.75, 0.9) if "x" in text else (0.88, 1.01)
            if not least * tall <= s.h <= most * tall:
                n.why = f"uneven {c}"
                return n
            text += c
        a, b, top, low = row[0].x, row[-1].x + row[-1].w, row[0].y, row[0].y + tall
        rest += [(s.x, s.y, s.w, s.h) for s in shapes if not any(s is q for q in row)]
        for near in (lambda x, w: a - x - w if x < a else 99, lambda x, w: x - b if x + w > b else 99):
            # a digit that ran into something else, was cut by the crop, or is half hidden and left in pieces
            if sum(max(0, min(y + h, low) - max(y, top)) for x, y, w, h in rest if near(x, w) < 0.3 * tall) > 0.35 * tall:
                n.why = "something beside it"
                return n
        if k.flank and _flank(crop, cover, row, outline, light) < k.flank:
            n.why = "something over its edge"
        elif not k.form.match(text):
            n.why = f"no number: {text}"
        else:
            n.text = text
    return n


def read(img: np.ndarray, kind: str, x: float, y: float, light: float = 1.0) -> Number:
    """The number of a kind at a place (its middle)."""
    H, W = img.shape[:2]
    k, scale = KINDS[kind], REF / H
    x0, y0 = max(0, round(x * W - k.w / scale)), max(0, round(y * H - k.h / scale))
    crop = img[y0:round(y * H + k.h / scale), x0:round(x * W + k.w / scale)]
    if crop.shape[0] < 8 or crop.shape[1] < 8:
        return Number(kind, None, x, y, "off the screen")
    if abs(scale - 1) > 0.02:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    cx, cy = (x * W - x0) * scale, (y * H - y0) * scale
    if kind == "cost":  # cards lean outwards, more so away from the middle
        turn = cv2.getRotationMatrix2D((cx - 0.5, cy - 0.5), LEAN * (x - 0.4445), 1)
        crop = cv2.warpAffine(crop, turn, (crop.shape[1], crop.shape[0]), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    best = Number(kind, None, cx, cy, "nothing there")
    for fill, outline in k.inks:
        cover = _cover(crop, fill, outline, light)
        two = [_judge(kind, crop, cover, outline, light, cx, cy, cut) for cut in (0.5, 0.7)]
        sure = [n for n in two if n.text]
        n = (sure or two)[0]
        if len(sure) == 2 and sure[0].text != sure[1].text:
            n.text, n.why = None, f"{sure[0].text} or {sure[1].text}"
        if n.text and best.text:
            best.text, best.why = None, "two colours"
            break
        if n.text or (bool(n.ring), n.height > 0) > (bool(best.ring), best.height > 0):
            best = n
    best.x, best.y = (x0 + best.x / scale) / W, (y0 + best.y / scale) / H
    return best


def _words(img: np.ndarray, fill, light: float, box, low: float, high: float) -> list[tuple]:
    """Middle, height and count of the lines of digit-sized shapes in a fill colour. box and result: pixels at REF."""
    x0, y0, x1, y1 = box
    f, tol = np.array(fill, np.float32) * light, (70 if fill == CREAM else 22 if fill == SALMON else 60) * light
    m = cv2.inRange(img[y0:y1, x0:x1], np.clip(f - tol, 0, 255), np.clip(f + tol, 0, 255))
    st = cv2.connectedComponentsWithStats(m, connectivity=8)[2][1:]
    ok = (st[:, 3] >= 0.55 * low) & (st[:, 3] <= high + 2) & (st[:, 2] >= 2) & (st[:, 2] <= 1.6 * high) & (st[:, 4] > 8)
    words: list[list] = []
    for x, y, w, h, _ in sorted(st[ok].tolist()):
        for q in reversed(words):
            a = q[-1]
            if -3 < x - a[0] - a[2] < 0.4 * high and abs(y + h - a[1] - a[3]) < 0.35 * high:
                q.append((x, y, w, h))
                break
        else:
            words.append([(x, y, w, h)])
    out = []
    for q in words:
        t = max(b[3] for b in q)
        if low - 1 <= t <= high + 1:
            out.append((x0 + (q[0][0] + q[-1][0] + q[-1][2]) / 2, y0 + q[0][1] + q[0][3] / 2, t, len(q)))
    return out


def _has_icon(img: np.ndarray, x: float, y: float, light: float) -> bool:
    """Is a red weapon or a purple card just right of and above a number?"""
    c = img[max(0, int(y - 34)):int(y), int(x):int(x + 42)].astype(np.int16)
    if c.size == 0:
        return False
    b, g, r = c[..., 0], c[..., 1], c[..., 2]
    red = (r > 150 * light) & (g < 0.55 * r) & (b < 0.55 * r) & (abs(g - b) < 45 * light)
    purple = (b > 90 * light) & (g < 0.75 * b) & (r > 1.1 * g) & (r < 0.95 * b)
    return bool(red.sum() > 60 or purple.sum() > 180)


def find(img: np.ndarray) -> list[Number] | None:
    """All numbers of a fight, with their places; None if no fight is on the screen (no energy number)."""
    H, W = img.shape[:2]
    if abs(H - REF) > 2:
        img = cv2.resize(img, (round(W * REF / H), REF), interpolation=cv2.INTER_AREA if H > REF else cv2.INTER_CUBIC)
        H, W = img.shape[:2]
    for light in (1.0, DIM):
        energy = read(img, "energy", 0.0848, 0.8247, light)
        if energy.text:
            break
    else:
        return None
    out = [energy]

    def look(kind, x, y, light=light):
        n = read(img, kind, x / W, y / H, light)
        if not n.ring:  # not a number of this kind
            return None
        if any(o.kind == kind and abs(o.x - n.x) * W < 6 and abs(o.y - n.y) * H < 6 for o in out):
            return None
        out.append(n)
        return n

    low = _words(img, CREAM, light, (0, int(0.55 * H), W, int(0.80 * H)), 8, 19)
    bars = []
    for x, y, t, count in low:
        if count >= 3 and t >= 11:
            n = read(img, "hp", x / W, y / H, light)
            if n.ring:
                look("hp", x, y)
                bars.append((x, y, (n.height or t) / 17.3, n.ring == SHIELDED))
    small = low + _words(img, SALMON, light, (0, int(0.60 * H), W, int(0.80 * H)), 8.5, 15)
    for x, y, z, blocked in bars:
        if blocked:  # a blue bar has a shield with a number at its left end
            left = [w for w in low if abs(w[1] - y) < 5 and 70 * z < x - w[0] < 440 and w[3] < 4 and 0.8 < w[2] / (17 * z) < 1.2
                    and not any(w[0] < o[0] < x for o in bars)]
            if not left or look("block", *max(left)[:2]) is None:
                out.append(Number("block", None, (x - 117 * z) / W, y / H, "no shield found"))
        for w in small:
            if abs(w[1] - y - 41 * z) < 5 and abs(w[0] - x) < 420 * z and w[2] < 14.5 * z:
                look("stack", *w[:2])
    for x, y, t, count in _words(img, CREAM, light, (0, int(0.13 * H), W, int(0.66 * H)), 11, 19):
        if count < 6 and _has_icon(img, x, y, light):
            look("intent", x, y)
    for fill in (CREAM, SALMON, GREEN):
        for x, y, t, count in _words(img, fill, 1.0, (int(0.13 * W), int(0.76 * H), int(0.80 * W), int(0.94 * H)), 15, 24):
            if count == 1:
                n = read(img, "cost", x / W, y / H, 1.0)
                if n.ring and n.like > 0.72:  # the + of a card's name is like no digit
                    look("cost", x, y, 1.0)
    return out
