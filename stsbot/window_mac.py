"""macOS side of window.py: the Quartz window list, the app in front, and screen pictures.

Quartz gives window positions in points, which is also what the mouse uses, so GameWindow is in points here.
Pictures come in real pixels (twice as many each way on a Retina screen); everything read from a picture is
turned into fractions of it, so the two never mix.

pyobjc is imported inside the functions, so this file can be imported (and its arithmetic tested) anywhere.
"""

from __future__ import annotations

import re
import subprocess
import threading
from pathlib import PurePosixPath

import cv2
import numpy as np

from .pause import pause
from .window import GameWindow, grab_region

# Compared without spaces, punctuation or case, against the app's shown name, its .app and its executable.
GAME_NAME = "slaythespire2"
MAX_WIDTH = 2560  # the width everything was measured at; larger (Retina) pictures are shrunk to it
ASPECT = 16 / 9
TITLEBAR_RANGE = (20, 45)  # points; what is left over a 16:9 picture in this range is the title bar


def frameworks():
    """(Quartz, AppKit), or a clear error where pyobjc is missing."""
    try:
        import AppKit
        import Quartz
    except ImportError as e:
        raise RuntimeError("StsBot needs macOS with pyobjc here: pip install -r requirements.txt") from e
    return Quartz, AppKit


# ---------- arithmetic (no system calls)
def is_game_name(*names: str | None) -> bool:
    return any(re.sub(r"[^a-z0-9]", "", (n or "").lower()) == GAME_NAME for n in names)


def content_rect(bounds: tuple[float, float, float, float], displays: list[tuple[float, float, float, float]],
                 titlebar: float) -> tuple[int, int, int, int]:
    """The game's picture on the screen: x, y, w, h in points, from the whole window's rectangle.

    First the title bar goes. A full-screen window has none, nor has an exact 16:9 one (borderless). Otherwise
    the height left over a 16:9 picture is the title bar if it is about that size (its height differs between
    macOS versions); failing that, the system's `titlebar` height is used.
    Then the black bars go: the game keeps its picture at 16:9 in the middle of whatever is left."""
    x, y, w, h = bounds
    extra = h - w / ASPECT
    if any(fills(bounds, d) for d in displays) or abs(extra) <= 1:
        bar = 0.0
    elif TITLEBAR_RANGE[0] <= extra <= TITLEBAR_RANGE[1]:
        bar = extra
    else:
        bar = titlebar
    y, h = y + bar, h - bar
    pw, ph = min(w, h * ASPECT), min(h, w / ASPECT)
    left, top = round(x + (w - pw) / 2), round(y + (h - ph) / 2)
    return left, top, round(pw), round(ph)


def fills(bounds: tuple[float, float, float, float], display: tuple[float, float, float, float]) -> bool:
    """Is it a full-screen window? macOS can keep the menu bar's strip free above one, even while no bar shows."""
    x, y, w, h = bounds
    dx, dy, dw, dh = display
    return (abs(x - dx) <= 1 and abs(w - dw) <= 1 and abs(y + h - dy - dh) <= 1
            and -1 <= y - dy <= TITLEBAR_RANGE[1])


def fit_width(img: np.ndarray) -> np.ndarray:
    """Shrink a Retina picture to the width the screen reading was measured at; smaller ones stay as they are."""
    h, w = img.shape[:2]
    if w <= MAX_WIDTH:
        return img
    return cv2.resize(img, (MAX_WIDTH, round(h * MAX_WIDTH / w)), interpolation=cv2.INTER_AREA)


def top_app(windows: list[dict]) -> int | None:
    """The process whose ordinary window is frontmost, from the on-screen window list (front to back).
    Layers other than 0 are the menu bar, the Dock, notifications and the like."""
    for w in windows:
        b = w["kCGWindowBounds"]
        if (w.get("kCGWindowLayer", 0) == 0 and w.get("kCGWindowAlpha", 1) > 0
                and b["Width"] > 100 and b["Height"] > 100):
            return w["kCGWindowOwnerPID"]
    return None


# ---------- system calls
def _app(pid: int):
    return frameworks()[1].NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)


def _app_names(pid: int) -> list[str]:
    app = _app(pid)
    if app is None:
        return []
    urls = [u.path() for u in (app.bundleURL(), app.executableURL()) if u is not None]
    return [app.localizedName() or "", *(PurePosixPath(p).name.removesuffix(".app") for p in urls)]


def find_game() -> GameWindow | None:
    Q, AppKit = frameworks()
    # All windows, not only those on screen: a full-screen game is in its own Space while Terminal is in front.
    windows = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionAll | Q.kCGWindowListExcludeDesktopElements,
                                           Q.kCGNullWindowID) or []
    names: dict[int, list[str]] = {}
    found = []
    for w in windows:
        b, pid = w["kCGWindowBounds"], w["kCGWindowOwnerPID"]
        if b["Width"] <= 100 or b["Height"] <= 100:
            continue
        if pid not in names:
            names[pid] = [w.get("kCGWindowOwnerName") or "", *_app_names(pid)]
        if is_game_name(*names[pid]):
            found.append((bool(w.get("kCGWindowIsOnscreen")), b["Width"] * b["Height"], w))
    if not found:
        return None
    w = max(found, key=lambda f: f[:2])[2]
    b, pid = w["kCGWindowBounds"], w["kCGWindowOwnerPID"]
    _, ids, n = Q.CGGetActiveDisplayList(16, None, None)
    displays = [(r.origin.x, r.origin.y, r.size.width, r.size.height) for r in map(Q.CGDisplayBounds, ids[:n])]
    frame = AppKit.NSMakeRect(0, 0, 1000, 1000)
    inner = AppKit.NSWindow.contentRectForFrameRect_styleMask_(frame, AppKit.NSWindowStyleMaskTitled)
    x, y, width, height = content_rect((b["X"], b["Y"], b["Width"], b["Height"]), displays, 1000 - inner.size.height)
    title = w.get("kCGWindowName") or w.get("kCGWindowOwnerName") or ""
    return GameWindow(w["kCGWindowNumber"], title, x, y, width, height, pid)


def is_foreground(win: GameWindow) -> bool:
    """The game has the frontmost window and is the active app (so neither clicks nor keys go elsewhere)."""
    Q, AppKit = frameworks()
    windows = Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements,
                                           Q.kCGNullWindowID) or []
    if top_app(windows) != win.pid:
        return False
    if threading.current_thread() is not threading.main_thread():
        return True  # the active app is only kept up to date for the main thread
    # NSWorkspace learns of app switches through the run loop, which a plain Python program never runs.
    while Q.CFRunLoopRunInMode(Q.kCFRunLoopDefaultMode, 0, True) == Q.kCFRunLoopRunHandledSource:
        pass
    front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    return front is not None and front.processIdentifier() == win.pid


def bring_to_front(win: GameWindow) -> None:
    _, AppKit = frameworks()
    app = _app(win.pid)
    if app is None:
        return
    app.activateWithOptions_(AppKit.NSApplicationActivateAllWindows | AppKit.NSApplicationActivateIgnoringOtherApps)
    for _ in range(10):
        pause(0.05)
        if is_foreground(win):
            return
    # Newer macOS versions may ignore that from a program that is not in front itself; opening a running app works.
    if app.bundleURL() is not None:
        subprocess.run(["open", app.bundleURL().path()], check=False)


_may_capture = False


def grab(win: GameWindow) -> np.ndarray:
    global _may_capture
    if not _may_capture:
        Q, _ = frameworks()
        if not Q.CGPreflightScreenCaptureAccess():  # without it macOS hands out the bare desktop, not an error
            Q.CGRequestScreenCaptureAccess()
            raise RuntimeError("macOS does not let this program see the screen. Allow the app you run it from (Terminal) "
                               "under System Settings > Privacy & Security > Screen Recording, then restart that app.")
        import mss.darwin
        mss.darwin.IMAGE_OPTIONS &= ~mss.darwin.kCGWindowImageNominalResolution  # real pixels, not points
        _may_capture = True
    return fit_width(grab_region(win))
