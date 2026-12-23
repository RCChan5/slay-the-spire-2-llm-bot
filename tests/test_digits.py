"""The digit matcher (stsbot/digits.py) on numbers painted here from its own stored pictures; no screenshots needed
(run: python -m tests.test_digits). With --shots it also reads the saved fights of tests/fights_mac.json that are in
shots/ and counts right, not sure and wrong; a wrong number fails."""

import json
import sys
from pathlib import Path

import cv2
import numpy as np

from stsbot import digits as D

ROOT = Path(__file__).resolve().parent.parent
W, H = 1867, 1050
d = np.load(ROOT / "stsbot" / "digits.npz")


def paint(img, kind, text, x, y, high, ink=0, light=1.0):
    """Draw a number with its outline, its middle at a place."""
    fill, outline = D.KINDS[kind].inks[ink]
    big, at, glyphs = 8, 0, []
    for c in text:
        p = d["pics"][np.flatnonzero(d["chars"] == c)[0]].astype(np.float32) / 255
        p = p[1:-1, np.flatnonzero(p.max(0) > 0.3)]
        k = high * big / p.shape[0]
        p = cv2.resize(p, (max(1, round(p.shape[1] * k)), round(high * big)), interpolation=cv2.INTER_CUBIC)
        glyphs.append((at, p))
        at += p.shape[1] + round(1.6 * big)
    pad = 6 * big
    m = np.zeros((round(high * big) + 2 * pad, at + 2 * pad), np.float32)
    for x0, p in glyphs:
        m[pad:pad + p.shape[0], pad + x0:pad + x0 + p.shape[1]] = p > 0.5
    ring = cv2.dilate(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5 * big, 5 * big)))
    size = (m.shape[1] // big, m.shape[0] // big)
    m, ring = (cv2.resize(v, size, interpolation=cv2.INTER_AREA)[..., None] for v in (m, ring))
    x0, y0 = round(x * W - size[0] / 2), round(y * H - size[1] / 2)
    part = img[y0:y0 + size[1], x0:x0 + size[0]]
    part[:] = part * (1 - ring) + ring * light * (np.array(outline or (10, 10, 10)) * (1 - m) + np.array(fill) * m)


def blank():
    return np.full((H, W, 3), 60, np.uint8)


failed = 0


def check(what, got, want):
    global failed
    if got != want:
        failed += 1
        print(f"FAIL {what}: {got}, should be {want}")


for kind, high, ink, texts in (
    ("energy", 26, 0, ("3/3", "0/4", "12/3")), ("hp", 17, 0, ("32/80", "7/45", "106/119")), ("hp", 13, 1, ("58/62",)),
    ("block", 17, 0, ("5", "18", "40")), ("stack", 12, 0, ("2", "16")), ("stack", 12, 1, ("3",)),
    ("intent", 16, 0, ("14", "8")), ("cost", 19, 0, ("0", "2")), ("cost", 19, 3, ("1",)), ("cost", 19, 4, ("0",)),
):
    for text in texts:
        img = blank()
        paint(img, kind, text, 0.4445, 0.5, high, ink)
        check(f"{kind} {text}", D.read(img, kind, 0.4445, 0.5).text, text)
        check(f"{kind} {text} at twice the size", D.read(cv2.resize(img, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST), kind, 0.4445, 0.5).text, text)

img = blank()
check("an empty place", D.read(img, "hp", 0.4, 0.5).text, None)
paint(img, "hp", "32/80", 0.4, 0.5, 17)
check("the wrong kind", D.read(img, "block", 0.4, 0.5).text, None)
x, y = round(0.4 * W), round(0.5 * H)
for left, right in ((-34, -25), (24, 34)):  # half of the first or the last digit; more of it is a known gap
    hidden = img.copy()
    hidden[y - 14:y + 14, x + left:x + right] = (200, 120, 40)
    check("a half covered digit", D.read(hidden, "hp", 0.4, 0.5).text, None)
half = img.copy()  # the first digit has run into something of the same colour
half[y - 14:y + 3, x - 60:x - 22] = D.CREAM
check("a digit that ran into something", D.read(half, "hp", 0.4, 0.5).text, None)
img = blank()
check("no fight", D.find(img), None)
paint(img, "energy", "2/3", 0.0848, 0.8247, 26)
paint(img, "hp", "32/80", 0.25, 0.70, 17)
check("a fight", [(n.kind, n.text) for n in D.find(img)], [("energy", "2/3"), ("hp", "32/80")])

if "--shots" in sys.argv:
    right = unsure = wrong = 0
    for shot, want in json.loads((ROOT / "tests" / "fights_mac.json").read_text(encoding="utf-8")).items():
        img = cv2.imread(str(ROOT / "shots" / f"{shot}.png"))
        if img is None:
            print(f"skip {shot} (not saved)")
            continue
        got = D.find(img) or []
        known = {"energy": [[want["energy"], 0.0848, 0.8247]], "hp": want["hp"], "stack": want["stacks"],
                 "block": want["enemy_blocks"] + ([want["block"]] if want["block"] else []),
                 "intent": want["intents"], "cost": [c[1:] for c in want["cards"]]}
        for kind, items in known.items():
            mine = [n for n in got if n.kind == kind and n.text]
            for value, x, y in items:
                n = next((n for n in mine if x is not None and abs(n.x - x) < 0.01 and abs(n.y - y) < 0.02), None)
                if n is None:
                    unsure += 1
                    continue
                mine.remove(n)
                right += n.text == str(value)
                if n.text != str(value):
                    wrong += 1
                    print(f"  {shot} {kind}: read as {n.text}, really {value}")
            for n in mine:
                wrong += 1
                print(f"  {shot} {kind}: read {n.text} at {n.x:.3f} {n.y:.3f}, where nothing is")
    print(f"saved fights: {right} right, {unsure} not sure, {wrong} wrong")
    failed += wrong

print("FAILED" if failed else "ok")
sys.exit(bool(failed))
