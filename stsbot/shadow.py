"""The digit matcher (digits.py) reads along with the big reader and is compared with it; it decides nothing.

Before a number of the matcher may count it has to pass two checks, which are tried here as well:
- the same number stood at the same place in the picture taken just before (a damage number that flies past does not);
- it is not the last known number with a digit gone at one end (65/83 read as 5/83). That can be a real change too, but
  then the big reader is asked.

Each look is one line in the log (kind "digits"); pictures of different readings go to shots/digits_*.png.
    python -m tools.digitsreport      # the score so far
"""

from __future__ import annotations

import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

import numpy as np

from . import digits
from .digits import Number
from .screen import Combat

Place = tuple[str, str, float, float]  # kind, text, x, y
NEAR = {"energy": (0.03, 0.03), "hp": (0.02, 0.015), "block": (0.02, 0.015), "cost": (0.02, 0.025),
        "stack": (0.009, 0.015), "intent": (0.02, 0.025)}
SAME_PLACE = 0.006


def of_reader(c: Combat) -> list[Place]:
    """What the big reader (with the tooltips and the counting) made of a fight, as the matcher would say it."""
    out = [("energy", f"{c.energy}/{c.max_energy}", 0.0848, 0.8247), ("hp", f"{c.hp}/{c.max_hp}", c.player_x, c.player_y)]
    if c.block:
        out.append(("block", str(c.block), c.player_x - 0.063, c.player_y))
    out += [("stack", str(n), x, y) for x, y, n in c.status_slots]
    for e in c.enemies:
        out.append(("hp", f"{e.hp}/{e.max_hp}", e.x, e.y))
        if e.block:
            out.append(("block", str(e.block), e.x - 0.063, e.y))
        out += [("stack", str(n), x, y) for x, y, n in e.status_slots]
        if e.intent_pos and e.intent_damage:
            out.append(("intent", str(e.intent_damage) + (f"x{e.intent_hits}" if e.intent_hits > 1 else ""), *e.intent_pos))
    for h in c.hand:
        if h.cost is not None and not h.x_cost:
            out.append(("cost", str(h.cost), h.x - 0.0555, h.y - 0.0111 - 0.0747 * (h.x - 0.5)))
    return out


def seen_twice(now: list[Number], before: list[Number] | None) -> None:
    """Numbers that the picture before did not show at the same place are not sure."""
    for n in now:
        if n.text and not any(o.kind == n.kind and o.text == n.text and abs(o.x - n.x) < SAME_PLACE and abs(o.y - n.y) < SAME_PLACE
                              for o in before or []):
            n.text, n.why = None, f"{n.text} only in one picture"


def lost_digit(new: str, old: str) -> bool:
    """Is a number the old one without its first or last digits?"""
    a, b = (s.replace("x", "/").split("/") for s in (new, old))
    return len(a) == len(b) and any(len(p) < len(q) and (q.startswith(p) or q.endswith(p)) for p, q in zip(a, b))


def not_cut(now: list[Number], known: list[Place]) -> None:
    for n in now:
        old = next((o for o in known if o[0] == n.kind and abs(o[2] - n.x) < NEAR[n.kind][0] and abs(o[3] - n.y) < NEAR[n.kind][1]), None)
        if n.text and old and lost_digit(n.text, old[1]):
            n.text, n.why = None, f"{n.text} may be {old[1]} with a digit covered"


def compare(numbers: list[Number], read: list[Place]) -> dict:
    """{"same": {kind: count}, "unsure": ..., "missing": ..., "differ": [[kind, matcher, reader, x, y]], "extra": [...]}.
    unsure: found but not told; missing: not found at all; extra: told, where the big reader has nothing."""
    out = {"same": {}, "unsure": {}, "missing": {}, "differ": [], "extra": []}
    left = list(numbers)
    for kind, text, x, y in read:
        dx, dy = NEAR[kind]
        if kind == "block":  # a shield stands at the left end of its bar, and bars differ in width
            close = [n for n in left if n.kind == kind and abs(n.y - y) < dy and -0.17 < n.x - x < 0.03]
        else:
            close = [n for n in left if n.kind == kind and abs(n.x - x) < dx and abs(n.y - y) < dy]
        n = min(close, key=lambda n: abs(n.x - x) + abs(n.y - y), default=None)
        if n is None:
            out["missing"][kind] = out["missing"].get(kind, 0) + 1
            continue
        left.remove(n)
        if n.text is None:
            out["unsure"][kind] = out["unsure"].get(kind, 0) + 1
        elif n.text == text:
            out["same"][kind] = out["same"].get(kind, 0) + 1
        else:
            out["differ"].append([kind, n.text, text, round(n.x, 3), round(n.y, 3)])
    out["extra"] = [[n.kind, n.text, round(n.x, 3), round(n.y, 3)] for n in left if n.text]
    return out


class Shadow:
    """Compares in a thread of its own, so the bot does not wait. A look that comes while it is busy is left out."""

    PICTURES = 60  # at most, for each start of the bot

    def __init__(self, log: Callable, save: Callable):
        self.log, self.save = log, save
        self.worker = ThreadPoolExecutor(1, thread_name_prefix="digits")
        self.job: Future | None = None
        self.known: list[Place] = []
        self.pictures = 0

    def look(self, img: np.ndarray, before: np.ndarray | None, c: Combat) -> bool:
        if self.job is not None and not self.job.done():
            return False
        self.job = self.worker.submit(self._look, img, before, of_reader(c), c.turn)
        return True

    def _look(self, img, before, read: list[Place], turn: int) -> None:
        try:
            t = time.perf_counter()
            now = digits.find(img)
            secs = time.perf_counter() - t
            if now is None:
                self.log(kind="digits", turn=turn, seconds=round(secs, 3), nothing=True)
                return
            plain = compare(now, read)
            if before is not None:
                seen_twice(now, digits.find(before))
            not_cut(now, self.known)
            checked = compare(now, read)
            self.known = read
            self.log(kind="digits", turn=turn, seconds=round(secs, 3), twice=before is not None, plain=plain, checked=checked)
            if (plain["differ"] or plain["extra"]) and self.pictures < self.PICTURES:
                self.pictures += 1
                self.save(img, "digits")
        except Exception as e:  # noqa: BLE001 - it only watches: nothing it does may stop the bot
            self.log(kind="digits", turn=turn, error=repr(e)[:200])
