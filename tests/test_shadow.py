"""The digit matcher beside the big reader (run: python -m tests.test_shadow)."""

import copy
import sys

from stsbot import digits, ideas, shadow
from stsbot.digits import Number
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


fight = Combat(65, 83, 32, 2, 3, 4, [Card("Strike", 1, 0.45, 0.83), Card("Whirlwind", None, 0.55, 0.83)],
               [Enemy(40, 50, 0.72, 0.7, 7, 3, intent_pos=(0.71, 0.4), status_slots=[(0.70, 0.74, 5)])], 0.26)
right = [Number("energy", "2/3", 0.085, 0.825), Number("hp", "65/83", 0.26, 0.698), Number("block", "32", 0.197, 0.698),
         Number("hp", "40/50", 0.72, 0.7), Number("stack", "5", 0.70, 0.74), Number("intent", "7x3", 0.71, 0.4),
         Number("cost", "1", 0.3945, 0.8226)]


def with_(**texts):
    """The right numbers, some of them changed: hp0 is the first health number."""
    out = copy.deepcopy(right)
    for k, t in texts.items():
        [n for n in out if n.kind == k.rstrip("01")][int(k[-1]) if k[-1].isdigit() else 0].text = t
    return out


known = shadow.of_reader(fight)
got = shadow.compare(right, known)
check("all the same", (sum(got["same"].values()), got["unsure"], got["missing"], got["differ"], got["extra"]), (7, {}, {}, [], []))
got = shadow.compare(with_(block="2", intent=None)[:-1] + [Number("stack", "9", 0.9, 0.74)], known)
check("each kind of difference", (got["differ"], got["unsure"], got["missing"], [e[:2] for e in got["extra"]]),
      ([["block", "2", "32", 0.197, 0.698]], {"intent": 1}, {"cost": 1}, [["stack", "9"]]))
wide = with_()
wide[2].x = 0.10  # the shield of a very wide bar
check("a shield far to the left", shadow.compare(wide, known)["same"]["block"], 1)

now = with_()
shadow.seen_twice(now, with_(hp0="60/83"))
check("a number that changed between the two pictures is not sure", [n.text for n in now if n.kind == "hp"], [None, "40/50"])
now = with_()
shadow.seen_twice(now, None)
check("no picture before: nothing is sure", {n.text for n in now}, {None})
check("a digit gone at one end", [shadow.lost_digit(a, b) for a, b in (
    ("5/83", "65/83"), ("6/83", "65/83"), ("32/8", "32/80"), ("2", "32"), ("7", "7x3"), ("1x3", "11x3"))],
      [True, True, True, True, False, True])
check("a real change", [shadow.lost_digit(a, b) for a, b in (("58/83", "65/83"), ("9/83", "65/83"), ("32", "2"), ("4", "12"), ("5", "5"))],
      [False] * 5)
now = with_(hp0="5/83", block="40")
shadow.not_cut(now, known)
check("such a number is not sure, a new one stays", [n.text for n in now[1:3]], [None, "40"])


def looks(*frames, before=True):
    """The log and the pictures after looking at frames (lists of numbers, None: no fight, an exception: raised)."""
    log, saved, answers = [], [], []
    for f in frames:
        answers += [f, copy.deepcopy(f)] if before and isinstance(f, list) else [f]

    def find(img):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    real, digits.find = digits.find, find
    s = shadow.Shadow(lambda **k: log.append(k), lambda img, name: saved.append(name))
    for _ in frames:
        s.look("picture", "before" if before else None, fight)
        s.job.result()
    s.worker.shutdown()
    digits.find = real
    return log, saved


log, saved = looks(with_(), with_(block="2"))
check("the first look, then a lost digit: alone it differs, after the checks it is not sure",
      ([r["plain"]["differ"] for r in log], log[1]["checked"]["differ"], log[1]["checked"]["unsure"], saved),
      ([[], [["block", "2", "32", 0.197, 0.698]]], [], {"block": 1}, ["digits"]))
log, saved = looks(None, ValueError("no"), with_())
check("no fight, or an error: noted, and it goes on", ([("nothing" in r, "error" in r) for r in log], log[2]["plain"]["same"]["hp"]),
      ([(True, False), (False, True), (False, False)], 2))
check("off until it is asked for", ideas.on("digits"), False)

print(f"test_shadow: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
