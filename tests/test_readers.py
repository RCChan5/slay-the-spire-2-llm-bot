"""Several groups of crops read at once by one model (run: python -m tests.test_readers). No model is loaded."""

import sys
import threading
import time
from types import SimpleNamespace as NS

import numpy as np

from stsbot import ideas, ocr

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


class Model:
    """Says how wide each crop is, and notes its groups and how many ran at the same time."""
    rec_batch_num = 6

    def __init__(self):
        self.lock, self.now, self.most, self.groups = threading.Lock(), 0, 0, []

    def __call__(self, args):
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.groups.append(sorted(c.shape[1] for c in args.img))
        time.sleep(0.02)
        with self.lock:
            self.now -= 1
        return NS(imgs=args.img, txts=tuple(str(c.shape[1]) for c in args.img), scores=tuple(c.shape[1] / 100 for c in args.img),
                  word_results=(None,) * len(args.img), elapse=0.02)


widths = [int(w) for w in np.random.default_rng(3).permutation(np.arange(10, 41))]
crops = [np.zeros((10, w, 3), np.uint8) for w in widths]
model = Model()
out = ocr.SharedReader(model, 3)(NS(img=crops, return_word_box=False))
check("every crop gets its own answer", out.txts, tuple(str(w) for w in widths))
check("and its own confidence", out.scores, tuple(w / 100 for w in widths))
check("a list of the same length for the words", len(out.word_results), len(widths))
check("the groups are those of one after the other", sorted(model.groups), [list(range(a, min(a + 6, 41))) for a in range(10, 41, 6)])
check("no more at once than asked for", model.most, 3)
model = Model()
ocr.SharedReader(model, 3)(NS(img=crops[:6], return_word_box=False))
check("a single group is read as before", len(model.groups), 1)
check("off until it is asked for", (ideas.on("readers"), ocr.Ocr("onnx").readers), (False, 1))

print(f"test_readers: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
