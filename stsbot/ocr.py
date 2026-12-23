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
from dataclasses import dataclass

import cv2
import numpy as np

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
NUMBER_WIDTH = 96  # the least width (at a height of 48) at which crops with a number are read
NUMBER_BATCH = 32
KNOWN_CROPS = 600  # a look at a fight asks for up to about 200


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
        return options

    OrtInferSession._init_sess_opts = staticmethod(quiet_options)


class Ocr:
    def __init__(self, device: str | None = None, models: str = "server"):
        self.device = device or default_device()
        self.models = models
        self._ocr = None
        self._rec = None
        self._known: dict[tuple, tuple[str, float]] = {}  # (shape, pixels) of a number's crop -> what it says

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
        new = {k: c for k, c in zip(keys, crops) if k not in self._known}
        if new:
            self._known.update(zip(new, self._recognize_new(list(new.values()))))
        out = [self._known[k] for k in keys]
        for k in keys:
            self._known[k] = self._known.pop(k)  # the oldest ones come first
        while len(self._known) > KNOWN_CROPS:
            del self._known[next(iter(self._known))]
        return out

    def _recognize_new(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        """The recognizer fills every crop up to its smallest width with empty space and reads that too. Numbers are
        far narrower than the 320 pixels meant for lines of text: at 96 this takes about a third of the time."""
        from rapidocr.ch_ppocr_rec.typings import TextRecInput

        rec = self._ocr._load_rec_model()
        shape, batch = rec.rec_image_shape, rec.rec_batch_num
        rec.rec_image_shape, rec.rec_batch_num = [shape[0], shape[1], NUMBER_WIDTH], NUMBER_BATCH
        try:
            r = rec(TextRecInput(img=crops, return_word_box=False))
        finally:
            rec.rec_image_shape, rec.rec_batch_num = shape, batch
        return list(zip(r.txts, r.scores))

    def read(self, image: np.ndarray, scale: float = 1.0) -> list[Line]:
        """Detect and read every text line. `scale` > 1 enlarges small crops first."""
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
