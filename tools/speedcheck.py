"""How long reading a fight takes, and whether the faster ways read the same. Uses the saved pictures in shots/ that
tests/fights.json names; needs neither the game nor the LLM. Do not run it beside the bot.

    python -m tools.speedcheck [--widths 240 160] [--ahead]
"""

import argparse
import json
import resource
import statistics
import sys
import time
from pathlib import Path

import cv2

from stsbot import ocr as ocrmod
from stsbot.ahead import Ahead
from stsbot.bot import intents_region, strip_region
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


def peak_mb() -> int:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // (1024 * 1024 if sys.platform == "darwin" else 1024)


def compare_ahead(shots, note):
    """The full read, the enemies' part and the player's icons: one after the other, then with ahead.py."""
    ocr = Ocr()
    ocr.read(shots[0][1])
    jobs, reads = {}, {}
    for n, img in shots:
        H, W = img.shape[:2]
        c = read_combat(ocr.read(img), W, H)
        if c is not None and c.enemies:
            jobs[n] = [((int(x0 * W), int(x1 * W), int(y0 * H), int(y1 * H)), s) for (x0, x1, y0, y1), s in (
                (intents_region(c.enemies), 2.0), (strip_region(c.player_x), 3.0))]
    ahead = Ahead(ocr)

    def one_by_one(n, img):
        return [ocr.read(img)] + [ocr.read(img[p[2]:p[3], p[0]:p[1]], s) for p, s in jobs[n]]

    def overlapped(n, img):
        ahead.start(img, jobs[n])
        full = ocr.read(img)
        return [full] + [ocr.read(img[p[2]:p[3], p[0]:p[1]], s) if (got := ahead.take(img, p, s)) is None else got
                         for p, s in jobs[n]]

    for what, f in (("one after the other", one_by_one), ("enemies read ahead", overlapped)):
        for n, img in shots:
            if n in jobs:
                ocr._known.clear()
                secs, out = timed(f, n, img)
                note(what, secs)
                if reads.setdefault(n, out) != out:
                    print(f"  {n}: reads differently with {what}")
        print(f"{what}: peak memory so far {peak_mb()} MB")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--widths", type=int, nargs="*", default=[], help="try the numbers at these widths too")
    ap.add_argument("--ahead", action="store_true", help="only this: the enemies read during the full read, or after it")
    args = ap.parse_args()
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

    if args.ahead:
        compare_ahead(shots, note)
        for what, secs in times.items():
            print(f"{what:45} median {statistics.median(secs):.2f} s, longest {max(secs):.2f} s ({len(secs)})")
        return
    ocr = Ocr()
    now = ocrmod.NUMBER_WIDTH
    old = full_reads(f"full read, numbers at width {now}", ocr)
    for width in args.widths:
        ocrmod.NUMBER_WIDTH = width
        new = full_reads(f"full read, numbers at width {width}", ocr)
        for n in old:
            if old[n] != new[n]:
                print(f"  {n}, width {width}: only at {now} {[x for x in old[n] if x not in new[n]]}, "
                      f"only now {[x for x in new[n] if x not in old[n]]}")
    ocrmod.NUMBER_WIDTH = now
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
