"""Find the Slay the Spire 2 window and grab its picture.

Uses only the window list (by program name) and a screen grab of the window's
client area. Nothing is read from or injected into the game's process.

    win = find_game()
    frame = grab(win)          # BGR numpy array, client area only

The system calls are in window_win.py (Windows) and window_mac.py (macOS).
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass

import mss
import numpy as np

from .pause import pause


@dataclass
class GameWindow:
    """The client area (no title bar), in the units the mouse uses: real pixels on Windows, points on a Mac."""

    hwnd: int  # window handle (Windows) or window number (Mac)
    title: str
    left: int
    top: int
    width: int
    height: int
    pid: int = 0  # the game's process; only filled in on a Mac

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """A point in the window's client area to a point on the screen."""
        return int(self.left + x), int(self.top + y)


_local = threading.local()  # mss objects only work in the thread that made them (the dashboard draws in threads)


def grab_region(win: GameWindow) -> np.ndarray:
    """The part of the screen under the client area, as a BGR image."""
    sct = getattr(_local, "sct", None)
    if sct is None:
        sct = _local.sct = mss.mss()
    shot = sct.grab({"left": win.left, "top": win.top, "width": win.width, "height": win.height})
    return np.ascontiguousarray(np.asarray(shot)[:, :, :3])


if sys.platform == "win32":
    from . import window_win as _system
else:
    from . import window_mac as _system


def find_game() -> GameWindow | None:
    """The game's largest visible top-level window, or None if it is not running."""
    return _system.find_game()


def find_settled(timeout: float = 4.0) -> GameWindow | None:
    """find_game() once the window holds still: macOS slides a full-screen game in from the side, and a place
    measured on the way would stay wrong for the whole session."""
    win = find_game()
    end = time.time() + timeout
    while win is not None and time.time() < end:
        pause(0.3)
        last, win = win, find_game()
        if win == last:
            break
    return win


def is_foreground(win: GameWindow) -> bool:
    return _system.is_foreground(win)


def bring_to_front(win: GameWindow) -> None:
    _system.bring_to_front(win)


def grab(win: GameWindow) -> np.ndarray:
    """The window's client area as a BGR image. The window must be visible on screen."""
    return _system.grab(win)
