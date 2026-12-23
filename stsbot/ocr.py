"""Local OCR: PaddleOCR (PP-OCRv5) on the GPU. On a Mac, where PaddleOCR takes about 11 s a screen on the CPU,
the same family of models (PP-OCRv6 small, inside the rapidocr package) through ONNX Runtime, with a second
look for single digits in fights (ocr_digits.py).
Adapted from the author's screen assistant.

    engine = Ocr()
    for line in engine.read(image):          # BGR image or crop
        print(line.text, line.box, line.confidence)
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import cv2
import numpy as np

from . import ideas

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

Box = tuple[int, int, int, int]  # x, y, w, h in the input image's pixels


@dataclass
class Line:
    text: str
    box: Box
    confidence: float

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.box
        return x + w / 2, y + h / 2


OUT_OF = re.compile(r"^(\d{1,3})\s*%\s*(\d{1,3})$")
WHOLE_SCREEN = 1200  # pixels; pictures at least this wide are the whole window, not a crop
KNOWN_CROPS = 600  # a look at a fight asks for up to about 200
# With the switch "readers": groups of crops read at the same time by one loaded model, and the processor threads of each.
# STSBOT_READERS=6x1 sets both (what is fastest depends on the machine: python -m tools.speedcheck --readers).
READERS, READER_THREADS = 4, 1
if m := re.fullmatch(r"([1-8])x([1-8])", os.environ.get("STSBOT_READERS", "")):
    READERS, READER_THREADS = int(m[1]), int(m[2])
_threads: int | None = None  # threads of the model being loaded; None: ONNX Runtime decides


def default_device() -> str:
    return "onnx" if sys.platform == "darwin" else "gpu:0"


def no_spinning():
    """Let ONNX Runtime's idle threads sleep instead of spin. With the game and other programs running, spinning
    threads made a fight take 4 s to read instead of 0.8 s on an M5 Ultra. rapidocr has no setting for it, and it
    loads its models at the first read, so its own function that makes the options is replaced for good."""
    from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

    make_options = OrtInferSession._init_sess_opts
    if make_options.__name__ == "quiet_options":
        return

    def quiet_options(cfg):
        options = make_options(cfg)
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        if _threads:
            options.intra_op_num_threads = _threads
        return options

    OrtInferSession._init_sess_opts = staticmethod(quiet_options)


class SharedReader:
    """rapidocr's recognizer, which reads its crops in groups of six, one group after the other. Here several groups are
    read at the same time by the same loaded model. The groups are the same as before, so the answers are too."""

    def __init__(self, rec, readers: int):
        self.rec, self.readers = rec, readers
        self.pool = ThreadPoolExecutor(readers, thread_name_prefix="reader")

    def __call__(self, args):
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        crops, size = args.img, self.rec.rec_batch_num
        if args.return_word_box or isinstance(crops, np.ndarray) or len(crops) <= size:
            return self.rec(args)
        order = np.argsort(np.array([c.shape[1] / float(c.shape[0]) for c in crops]))  # as rapidocr groups them
        groups = [order[i:i + size] for i in range(0, len(order), size)]
        parts = list(self.pool.map(lambda g: self.rec(TextRecInput(img=[crops[i] for i in g], return_word_box=False)), groups))
        found = {i: (t, s) for g, p in zip(groups, parts) for i, t, s in zip(g.tolist(), p.txts, p.scores)}
        out = parts[0]
        out.imgs = crops
        out.txts, out.scores = zip(*(found[i] for i in range(len(crops))))
        out.word_results = (None,) * len(crops)
        out.elapse = sum(p.elapse for p in parts)
        return out


class Ocr:
    def __init__(self, device: str | None = None, models: str = "server", readers: int | None = None,
                 threads: int | None = None):
        """readers: groups of crops read at the same time (ONNX only); threads: processor threads for each."""
        if readers is None:
            readers, threads = (READERS, READER_THREADS) if ideas.on("readers") else (1, None)
        self.readers, self.threads = readers, threads
        self.device = device or default_device()
        self.models = models
        self._ocr = None
        self._rec = None
        self.spent, self.reads = 0.0, 0  # seconds and number of reads that the bot waited for
        self._known: dict[tuple, tuple[str, float]] = {}  # (shape, pixels) of a number's crop -> what it says
        self._known_lock = threading.Lock()

    def _load_onnx(self):
        from rapidocr import RapidOCR

        no_spinning()
        self._ocr = RapidOCR(params={
            "Global.log_level": "error",
            "Global.use_cls": False,  # all text is upright
            "Global.text_score": 0.0,
            "Global.max_side_len": 2560,
            "Det.limit_type": "max",
            "Det.limit_side_len": 2560,
        })
        if self.readers > 1 or self.threads:
            global _threads
            _threads = self.threads
            try:
                self._ocr.text_rec = SharedReader(self._ocr._load_rec_model(), self.readers)
            finally:
                _threads = None

    def _load(self):
        if self.device == "onnx":
            return self._load_onnx()
        from paddleocr import PaddleOCR

        self._ocr = PaddleOCR(
            use_doc_orientation_classify=False,
            use_doc_unwarping=False,
            use_textline_orientation=False,
            text_detection_model_name=f"PP-OCRv5_{self.models}_det",
            text_recognition_model_name=f"PP-OCRv5_{self.models}_rec",
            text_det_limit_type="max",
            text_det_limit_side_len=2560,
            text_rec_score_thresh=0.0,
            device=self.device,
        )

    def _results(self, img: np.ndarray):
        """(text, score, corner points) of every line found."""
        if self.device == "onnx":
            r = self._ocr(img)
            # Now and then the slash of a health number is read as a percent sign ("80%80").
            return [] if r.txts is None else zip((OUT_OF.sub(r"\1/\2", t) for t in r.txts), r.scores, r.boxes)
        return [found for res in self._ocr.predict(img)
                for found in zip(res["rec_texts"], res["rec_scores"], res["rec_polys"])]

    def _recognize(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        """(text, confidence) of crops that hold one text each (ONNX only). A crop with exactly the same pixels as in
        the last few looks is not read again."""
        keys = [(c.shape, c.tobytes()) for c in crops]
        with self._known_lock:  # ahead.py reads in a second thread; the lock is not held while reading
            out = {k: self._known[k] for k in keys if k in self._known}
        new = {k: c for k, c in zip(keys, crops) if k not in out}
        if new:
            out.update(zip(new, self._recognize_new(list(new.values()))))
        with self._known_lock:
            for k, answer in out.items():
                self._known.pop(k, None)
                self._known[k] = answer  # the oldest ones come first
            while len(self._known) > KNOWN_CROPS:
                del self._known[next(iter(self._known))]
        return [out[k] for k in keys]

    def _recognize_new(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        """At the model's own width of 320 pixels, although numbers are far narrower: at 96 a screen took 0.8 s less, but
        on the Mac 6 was read as 26 and 10 as 0, and an 11 was missed (2026-12-23)."""
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        r = self._ocr._load_rec_model()(TextRecInput(img=crops, return_word_box=False))
        return list(zip(r.txts, r.scores))

    def read(self, image: np.ndarray, scale: float = 1.0) -> list[Line]:
        """Detect and read every text line. `scale` > 1 enlarges small crops first."""
        start = time.perf_counter()
        try:
            return self._read(image, scale)
        finally:
            if threading.current_thread() is threading.main_thread():  # what ahead.py reads holds nobody up
                self.spent += time.perf_counter() - start
                self.reads += 1

    def _read(self, image: np.ndarray, scale: float) -> list[Line]:
        if self._ocr is None:
            self._load()
        img = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale != 1 else image
        out: list[Line] = []
        for text, score, poly in self._results(img):
            if not text.strip():
                continue
            pts = np.asarray(poly, dtype=np.float32).reshape(-1, 2) / scale
            x0, y0 = np.floor(pts.min(axis=0)).astype(int)
            x1, y1 = np.ceil(pts.max(axis=0)).astype(int)
            out.append(Line(text.strip(), (int(x0), int(y0), int(x1 - x0), int(y1 - y0)), float(score)))
        if self.device == "onnx" and scale == 1 and img.shape[1] >= WHOLE_SCREEN:
            from .ocr_digits import add_numbers
            out = add_numbers(self._recognize, img, out)
        return sorted(out, key=lambda l: (l.box[1], l.box[0]))
