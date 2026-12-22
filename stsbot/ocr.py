"""Local OCR: PaddleOCR (PP-OCRv5) on the GPU; on a Mac, Apple's own Vision text recognition (PaddleOCR takes
about 11 s a screen on a Mac's CPU). Adapted from the author's screen assistant.

    engine = Ocr()
    for line in engine.read(image):          # BGR image or crop
        print(line.text, line.box, line.confidence)
"""

from __future__ import annotations

import os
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


def default_device() -> str:
    return "apple" if sys.platform == "darwin" else "gpu:0"


def pixel_box(x: float, y: float, w: float, h: float, W: int, H: int) -> Box:
    """Vision's box (fractions, measured from the bottom left) as pixels from the top left."""
    x0, y0 = int(np.floor(x * W)), int(np.floor((1 - y - h) * H))
    x1, y1 = int(np.ceil((x + w) * W)), int(np.ceil((1 - y) * H))
    return x0, y0, x1 - x0, y1 - y0


def read_apple(img: np.ndarray) -> list[Line]:
    """Every text line Apple's Vision finds, in the image's pixels."""
    import objc
    import Vision

    H, W = img.shape[:2]
    out: list[Line] = []
    with objc.autorelease_pool():  # without it a program with no run loop never frees the pictures
        data = cv2.imencode(".bmp", img)[1].tobytes()
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(["en-US"])
        request.setUsesLanguageCorrection_(False)  # card names and numbers are not ordinary English
        request.setMinimumTextHeight_(0.0)
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        ok, error = handler.performRequests_error_([request], None)
        if not ok:
            raise RuntimeError(f"Apple's text recognition failed: {error}")
        for found in request.results() or []:
            best = found.topCandidates_(1)
            if not best:
                continue
            b = found.boundingBox()
            out.append(Line(str(best[0].string()).strip(),
                            pixel_box(b.origin.x, b.origin.y, b.size.width, b.size.height, W, H),
                            float(best[0].confidence())))
    return [l for l in out if l.text]


class Ocr:
    def __init__(self, device: str | None = None, models: str = "server"):
        self.device = device or default_device()
        self.models = models
        self._ocr = None
        self._rec = None

    def _load(self):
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

    def read(self, image: np.ndarray, scale: float = 1.0) -> list[Line]:
        """Detect and read every text line. `scale` > 1 enlarges small crops first."""
        if self.device != "apple" and self._ocr is None:
            self._load()
        img = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC) if scale != 1 else image
        if self.device == "apple":
            out = [Line(l.text, tuple(round(v / scale) for v in l.box), l.confidence) for l in read_apple(img)]
            return sorted(out, key=lambda l: (l.box[1], l.box[0]))
        out: list[Line] = []
        for res in self._ocr.predict(img):
            for text, score, poly in zip(res["rec_texts"], res["rec_scores"], res["rec_polys"]):
                if not text.strip():
                    continue
                pts = np.asarray(poly, dtype=np.float32).reshape(-1, 2) / scale
                x0, y0 = np.floor(pts.min(axis=0)).astype(int)
                x1, y1 = np.ceil(pts.max(axis=0)).astype(int)
                out.append(Line(text.strip(), (int(x0), int(y0), int(x1 - x0), int(y1 - y0)), float(score)))
        return sorted(out, key=lambda l: (l.box[1], l.box[0]))
