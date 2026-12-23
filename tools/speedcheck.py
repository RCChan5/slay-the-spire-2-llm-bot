"""How long reading a fight takes, and whether the faster ways read the same. Uses the saved pictures in shots/ that
tests/fights.json names; needs neither the game nor the LLM. Do not run it beside the bot.

    python -m tools.speedcheck
"""

import json
import statistics
import time
from pathlib import Path

import cv2

from stsbot import ocr as ocrmod
from stsbot import priority
from stsbot.bot import intents_region
from stsbot.ocr import Ocr
from stsbot.screen import assign_intents, read_combat

ROOT = Path(__file__).resolve().parent.parent


def timed(f, *a, **k):
    t = time.perf_counter()
    out = f(*a, **k)
    return time.perf_counter() - t, out


def cut(img, region):
    x0, x1, y0, y1 = region
    H, W = img.shape[:2]
    return img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]


def intents(ocr, img, c, region):
    H, W = img.shape[:2]
    digits = [(l.text.strip(), region[0] + l.center[0] / W, region[2] + l.center[1] / H)
              for l in ocr.read(cut(img, region), scale=2.0)]
    for e in c.enemies:
        e.intent_pos, e.intent_damage, e.intent_hits = None, 0, 1
    assign_intents(c.enemies, digits)
    return [(round(e.x, 2), e.intent_damage, e.intent_hits) for e in c.enemies]


def main():
    shots = [(n, cv2.imread(str(p))) for n in json.loads((ROOT / "tests" / "fights.json").read_text(encoding="utf-8"))
             if (p := ROOT / "shots" / f"{n}.png").exists()]
    if not shots:
        raise SystemExit("no saved fights in shots/")
    times: dict[str, list[float]] = {}

    def note(what, secs):
        times.setdefault(what, []).append(secs)

    def full_reads(what, ocr):
        ocr.read(shots[0][1])
        out = {}
        for n, img in shots:
            ocr._known.clear()
            secs, lines = timed(ocr.read, img)
            note(what, secs)
            out[n] = sorted((l.text, l.box) for l in lines)
        return out

    print("scheduler priority at the start:", priority.scheduler_priority())
    width, batch = ocrmod.NUMBER_WIDTH, ocrmod.NUMBER_BATCH
    ocrmod.NUMBER_WIDTH, ocrmod.NUMBER_BATCH = 320, 6
    old = full_reads("full read, as before", Ocr())
    ocrmod.NUMBER_WIDTH, ocrmod.NUMBER_BATCH = width, batch
    new = full_reads("full read, narrow numbers", Ocr())
    for n in old:
        if old[n] != new[n]:
            print(f"  {n}: only before {[x for x in old[n] if x not in new[n]]}, only now {[x for x in new[n] if x not in old[n]]}")
    print("after priority.normal():", priority.normal() or "no longer in the background", priority.scheduler_priority())
    ocr = Ocr()  # its threads start after the change
    full_reads("full read, narrow numbers, normal priority", ocr)
    for n, img in shots:
        secs, _ = timed(ocr.read, img)
        note("the same picture again", secs)
        c = read_combat(ocr.read(img), img.shape[1], img.shape[0])
        if c is None or not c.enemies:
            continue
        a, wide = timed(intents, ocr, img, c, (max(0, min(0.45, *(e.x - 0.12 for e in c.enemies))), 1.0, 0.12, 0.665))
        b, narrow = timed(intents, ocr, img, c, intents_region(c.enemies))
        note("intents, as before", a)
        note("intents, only around the enemies", b)
        if wide != narrow:
            print(f"  {n} intents: before {wide}, now {narrow}")
    for what, secs in times.items():
        print(f"{what:45} median {statistics.median(secs):.2f} s, longest {max(secs):.2f} s ({len(secs)})")


if __name__ == "__main__":
    main()
