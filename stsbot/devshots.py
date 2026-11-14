"""Screenshots for building new screens (user's request, 2026-11-13): at the next shop the bot waits and a
background thread saves the screen every time it changes while the user browses, into shots/shop/."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import cv2
import numpy as np


class ShopCapture:
    def __init__(self, folder: Path, every: float = 0.7, max_shots: int = 40, max_secs: float = 300.0):
        self.folder, self.every, self.max_shots, self.max_secs = folder, every, max_shots, max_secs
        self.running = False
        self.saved = 0
        self._thread: threading.Thread | None = None

    def start(self, grab) -> bool:
        """Start saving (once); True the first time."""
        if self.running or self.saved:
            return False
        self.folder.mkdir(parents=True, exist_ok=True)
        self.running = True
        self._thread = threading.Thread(target=self._loop, args=(grab,), daemon=True)
        self._thread.start()
        return True

    def stop(self) -> int:
        self.running = False
        if self._thread:
            self._thread.join(timeout=3)
        return self.saved

    def _loop(self, grab):
        last = None
        t0 = time.time()
        while self.running and self.saved < self.max_shots and time.time() - t0 < self.max_secs:
            try:
                img = grab()
            except Exception:
                time.sleep(self.every)
                continue
            small = cv2.cvtColor(cv2.resize(img, (320, 180)), cv2.COLOR_BGR2GRAY).astype(np.int16)
            if last is None or float(np.mean(np.abs(small - last))) > 3.0:
                cv2.imwrite(str(self.folder / time.strftime(f"shop_%Y%m%d_%H%M%S_{self.saved:02d}.png")), img)
                self.saved += 1
                last = small
            time.sleep(self.every)
        self.running = False
