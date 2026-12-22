"""The 'stuck' ding (user's request, 2026-11-13): the system's own sound (Windows Ding, or Glass on a Mac), played without waiting."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

DING = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Media" / "Windows Ding.wav"


def ding() -> None:
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["afplay", "/System/Library/Sounds/Glass.aiff"])
            return
        import winsound
        if DING.exists():
            winsound.PlaySound(str(DING), winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        print("\a", end="", flush=True)  # no sound to play: the terminal bell
