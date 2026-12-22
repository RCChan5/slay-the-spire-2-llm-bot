"""Mouse and keyboard, sent the way a real mouse and keyboard would: SendInput on Windows (inputs_win.py),
Quartz events on a Mac (inputs_mac.py).

Points are given as fractions of the game window (0..1), so the same plan works at any resolution.
Every action first checks the game is the window in front; it never clicks into another program.
"""

from __future__ import annotations

import random
import sys
import time

from .window import GameWindow, is_foreground

if sys.platform == "win32":
    from . import inputs_win as _system
else:
    from . import inputs_mac as _system


class NotInFront(RuntimeError):
    pass


def _check(win: GameWindow) -> None:
    if not is_foreground(win):
        raise NotInFront("Slay the Spire 2 is not the window in front; no input sent.")


def cursor_pos() -> tuple[int, int]:
    """Where the pointer is on the screen."""
    return _system.cursor_pos()


def move_px(sx: int, sy: int) -> None:
    """Move the pointer to a place on the screen (as GameWindow.to_screen gives it)."""
    _system.move_px(sx, sy)


def move(win: GameWindow, fx: float, fy: float, steps: int = 8, duration: float = 0.12) -> None:
    """Glide to a point given as fractions of the window (the game reacts to hover, so no jumps)."""
    _check(win)
    x0, y0 = cursor_pos()
    tx, ty = win.to_screen(fx * win.width, fy * win.height)
    for i in range(1, steps + 1):
        t = i / steps
        move_px(round(x0 + (tx - x0) * t), round(y0 + (ty - y0) * t))
        time.sleep(duration / steps)


def click(win: GameWindow, fx: float, fy: float, right: bool = False) -> None:
    move(win, fx, fy)
    time.sleep(0.05 + random.random() * 0.03)
    _check(win)
    _system.button(True, right)
    time.sleep(0.04)
    _system.button(False, right)


def drag(win: GameWindow, f0: tuple[float, float], f1: tuple[float, float]) -> None:
    move(win, *f0)
    _check(win)
    _system.button(True)
    time.sleep(0.08)
    move(win, *f1, steps=16, duration=0.25)
    time.sleep(0.08)
    _system.button(False)


def polyline(win: GameWindow, points: list[tuple[float, float]], step_time: float = 0.012, right: bool = False) -> None:
    """Press, move through the points (fractions of the window), release: one pen stroke."""
    if len(points) < 2:
        return
    _check(win)
    move_px(*win.to_screen(points[0][0] * win.width, points[0][1] * win.height))
    time.sleep(0.02)
    _system.button(True, right)
    for fx, fy in points[1:]:
        move_px(*win.to_screen(fx * win.width, fy * win.height))
        time.sleep(step_time)
    _system.button(False, right)
    time.sleep(0.02)


def wheel(win: GameWindow, notches: int) -> None:
    """Scroll: negative notches scroll down."""
    _check(win)
    for _ in range(abs(notches)):
        _system.notch(notches > 0)
        time.sleep(0.05)


def key(win: GameWindow, name: str) -> None:
    _check(win)
    _system.key_event(name, True)
    time.sleep(0.04)
    _system.key_event(name, False)
