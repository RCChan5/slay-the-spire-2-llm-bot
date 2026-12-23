"""Reads that will be needed next, done in a second thread while the whole screen is being read.

Both read the same picture with the same model, so nothing is loaded twice and the numbers are the ones that would have been
read one after the other. There is one such thread, so at most two reads run at once. (Several bots' worth of readers at
once ran the Mac out of memory on 2026-12-22.)
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor

import numpy as np

Pixels = tuple[int, int, int, int]  # x0, x1, y0, y1


class Ahead:
    def __init__(self, ocr):
        self.ocr = ocr
        self.worker = ThreadPoolExecutor(1, thread_name_prefix="ahead")
        self.img: np.ndarray | None = None
        self.jobs: dict[tuple[Pixels, float], Future] = {}

    def start(self, img: np.ndarray, places: list[tuple[Pixels, float]]) -> None:
        """Begin reading these parts (pixels, scale) of a picture. What is left from the one before is dropped."""
        self.drop()
        self.img = img
        for (x0, x1, y0, y1), scale in places:
            self.jobs[(x0, x1, y0, y1), scale] = self.worker.submit(self.ocr.read, img[y0:y1, x0:x1], scale)

    def take(self, img: np.ndarray, place: Pixels, scale: float) -> list | None:
        """The lines of a part that was begun for this very picture; None if it was not, or went wrong."""
        job = self.jobs.pop((place, scale), None) if img is self.img else None
        if job is None or job.cancel():  # not even begun: the caller is as fast
            return None
        try:
            return job.result()
        except Exception:  # noqa: BLE001 - whatever it was, the caller reads it itself
            return None

    def drop(self) -> None:
        for job in self.jobs.values():
            job.cancel()
        self.jobs.clear()
        self.img = None
