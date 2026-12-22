"""macOS side of inputs.py: Quartz events (CGEvent). Positions are in points, from the top left of the main screen."""

from __future__ import annotations


from .pause import pause
from .window_mac import frameworks

# Key positions (kVK_* in Carbon's Events.h): the same on every keyboard layout.
KEYS = {"enter": 36, "esc": 53, "space": 49, "e": 14,
        "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25, "0": 29}

_held: str | None = None  # the button that is down: a Mac wants "dragged" events instead of "moved" ones then
_allowed = False


def _post(event) -> None:
    global _allowed
    Q, _ = frameworks()
    if not _allowed:
        if not Q.CGPreflightPostEventAccess():  # without it macOS drops the events silently
            Q.CGRequestPostEventAccess()
            raise RuntimeError("macOS does not let this program use the mouse. Allow the app you run it from (Terminal) "
                               "under System Settings > Privacy & Security > Accessibility, then restart that app.")
        _allowed = True
    Q.CGEventPost(Q.kCGHIDEventTap, event)


def cursor_pos() -> tuple[int, int]:
    Q, _ = frameworks()
    p = Q.CGEventGetLocation(Q.CGEventCreate(None))
    return round(p.x), round(p.y)


def move_px(sx: int, sy: int) -> None:
    """Move the pointer to a point on the screen."""
    Q, _ = frameworks()
    kind = {None: Q.kCGEventMouseMoved, "left": Q.kCGEventLeftMouseDragged, "right": Q.kCGEventRightMouseDragged}[_held]
    which = Q.kCGMouseButtonRight if _held == "right" else Q.kCGMouseButtonLeft
    _post(Q.CGEventCreateMouseEvent(None, kind, (sx, sy), which))
    # Events arrive a moment later. Wait for it, or the bot reads the old position and takes the rest of the
    # move for the user's hand on the mouse.
    for _ in range(20):
        x, y = cursor_pos()
        if abs(x - sx) <= 1 and abs(y - sy) <= 1:
            break
        pause(0.001)


def button(down: bool, right: bool = False) -> None:
    global _held
    Q, _ = frameworks()
    if right:
        kind, which = (Q.kCGEventRightMouseDown if down else Q.kCGEventRightMouseUp), Q.kCGMouseButtonRight
    else:
        kind, which = (Q.kCGEventLeftMouseDown if down else Q.kCGEventLeftMouseUp), Q.kCGMouseButtonLeft
    event = Q.CGEventCreateMouseEvent(None, kind, cursor_pos(), which)
    Q.CGEventSetIntegerValueField(event, Q.kCGMouseEventClickState, 1)
    _post(event)
    _held = ("right" if right else "left") if down else None


def notch(up: bool) -> None:
    Q, _ = frameworks()
    _post(Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitLine, 1, 1 if up else -1))


def key_event(name: str, down: bool) -> None:
    Q, _ = frameworks()
    _post(Q.CGEventCreateKeyboardEvent(None, KEYS[name], down))
