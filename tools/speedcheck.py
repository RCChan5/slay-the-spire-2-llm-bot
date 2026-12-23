"""How long reading a fight takes, and whether two reads at once say the same. Uses the saved pictures in shots/ that
tests/fights.json names; needs neither the game nor the LLM. Do not run it beside the bot.

    python -m tools.speedcheck [--ahead | --readers]
"""

import argparse
import gc
import json
import resource
import statistics
import sys
import time
from pathlib import Path

import cv2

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


def compare_readers(shots, note):
    """Full reads with one model and more and more of its groups at the same time; stops when memory gets short.
    The first line is how the bot reads today."""
    import psutil

    want = None
    for readers, threads in ((1, None), (2, None), (2, 1), (4, 1), (4, 2), (6, 1)):
        if psutil.virtual_memory().percent > 80:
            print("more than 80% of the memory is in use: stopped")
            return
        what = f"{readers} at once, {threads or 'default'} thread(s) each"
        ocr = Ocr("onnx", readers=readers, threads=threads)
        ocr.read(shots[0][1])
        cpu, out = time.process_time(), {}
        for n, img in shots:
            ocr._known.clear()
            secs, lines = timed(ocr.read, img)
            note(what, secs)
            out[n] = sorted((l.text, l.box) for l in lines)
        want = want or out
        wrong = [n for n in out if out[n] != want[n]]
        print(f"{what}: {(time.process_time() - cpu) / len(shots):.1f} s of processor time a picture, memory now "
              f"{psutil.Process().memory_info().rss // 1024 ** 2} MB, reads differently: {', '.join(wrong) or 'none'}")
        del ocr
        gc.collect()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ahead", action="store_true", help="only this: the enemies read during the full read, or after it")
    ap.add_argument("--readers", action="store_true", help="only this: one model reading 1, 2, 4 and 6 groups at once")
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

    if args.ahead or args.readers:
        (compare_ahead if args.ahead else compare_readers)(shots, note)
        for what, secs in times.items():
            print(f"{what:45} median {statistics.median(secs):.2f} s, longest {max(secs):.2f} s ({len(secs)})")
        return
    ocr = Ocr()
    full_reads("full read", ocr)
    for n, img in shots:
        secs, _ = timed(ocr.read, img)
        note("the same picture again", secs)
        c = read_combat(ocr.read(img), img.shape[1], img.shape[0])
        if c is None or not c.enemies:
            continue
        secs, _ = timed(intents, ocr, img, c, intents_region(c.enemies))
        note("the enemies' part", secs)
    for what, secs in times.items():
        print(f"{what:45} median {statistics.median(secs):.2f} s, longest {max(secs):.2f} s ({len(secs)})")


if __name__ == "__main__":
    main()
