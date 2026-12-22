"""How many of the small numbers in saved fights are read (run: python -m tests.test_fights [--small]).

tests/fights.json holds what is really on 24 screenshots of shots/ (missing ones are skipped). --small shrinks
them to 1920x1080 first. A missing number is bad, a wrong one worse; the limits below are for all 24."""

import json
import sys
from pathlib import Path

import cv2

from stsbot.ocr import Ocr
from stsbot.screen import read_combat

ROOT = Path(__file__).resolve().parent.parent
KEY = json.loads((ROOT / "tests" / "fights.json").read_text(encoding="utf-8"))
MIN_RIGHT, MAX_WRONG = 0.93, 3
score = {k: [0, 0, 0] for k in ("cost", "block", "intent", "stack")}  # right, missing, wrong
junk = seen = 0
ocr = Ocr()


def count(shot, kind, got, want):
    i = 0 if got == want else 1 if got is None else 2
    score[kind][i] += 1
    if i:
        print(f"  {shot} {kind}: {'missing' if i == 1 else f'read as {got}'}, really {want}")


def nearest(items, x, y, dx, dy):
    """The item (x, y, value) closest to a place, taken out of the list."""
    close = [t for t in items if abs(t[0] - x) < dx and abs(t[1] - y) < dy]
    if not close:
        return None
    best = min(close, key=lambda t: abs(t[0] - x) + abs(t[1] - y))
    items.remove(best)
    return best[2]


for shot, want in KEY.items():
    p = ROOT / "shots" / f"{shot}.png"
    if not p.exists():
        print(f"skip {shot} (not saved)")
        continue
    img = cv2.imread(str(p))
    if "--small" in sys.argv:
        img = cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_AREA)
    H, W = img.shape[:2]
    c = read_combat(ocr.read(img), W, H)
    if c is None:
        print(f"FAIL {shot}: no fight read")
        junk += 1
        continue
    seen += 1
    hand = [(k.x, k.y, k.cost) for k in c.hand]
    for _, cost, x, y in want["cards"]:
        got = nearest(hand, x + 0.0555, y + 0.0111 + 0.0747 * (x + 0.0555 - 0.5), 0.03, 0.03)
        if cost != "X":  # Card.cost holds no X
            count(shot, "cost", got, cost)
    if want["block"]:
        count(shot, "block", c.block or None, want["block"][0])
    else:
        junk += bool(c.block)
    intents = [(*e.intent_pos, f"{e.intent_damage}x{e.intent_hits}") for e in c.enemies if e.intent_pos]
    for text, x, y in want["intents"]:
        count(shot, "intent", nearest(intents, x, y, 0.02, 0.03), text if "x" in text else f"{text}x1")
    stacks = [s for who in (c, *c.enemies) for s in who.status_slots]
    for n, x, y in want["stacks"]:
        count(shot, "stack", nearest(stacks, x, y, 0.008, 0.015), n)
    for kind, left in (("intent", intents), ("stack", stacks)):
        for x, y, v in left:
            junk += 1
            print(f"  {shot} {kind}: {v} at ({x:.3f}, {y:.3f}), really nothing")

right, missing, wrong = (sum(s[i] for s in score.values()) for i in range(3))
for kind, s in score.items():
    print(f"{kind:7} right {s[0]:3}  missing {s[1]:3}  wrong {s[2]:3}")
ok = right >= MIN_RIGHT * (right + missing + wrong) and wrong + junk <= MAX_WRONG
print(f"test_fights: {seen} pictures, {right} right, {missing} missing, {wrong} wrong, {junk} not there"
      + ("" if ok else "  FAIL"))
sys.exit(0 if ok else 1)
