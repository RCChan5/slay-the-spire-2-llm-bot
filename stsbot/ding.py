"""The 'stuck' ding (user's request, 2026-11-13): Windows' own Ding sound, played without waiting."""

from __future__ import annotations

import os
from pathlib import Path

DING = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Media" / "Windows Ding.wav"


def ding() -> None:
    try:
        import winsound
        if DING.exists():
            winsound.PlaySound(str(DING), winsound.SND_FILENAME | winsound.SND_ASYNC)
        else:
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        print("\a", end="", flush=True)  # not Windows: the terminal bell
