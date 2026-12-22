"""Windows side of inputs.py: SendInput."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt

from .window_win import user32

INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0001, 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_ABSOLUTE, MOUSEEVENTF_VIRTUALDESK = 0x8000, 0x4000
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP, KEYEVENTF_SCANCODE = 0x0002, 0x0008
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_void_p)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_void_p)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


def _send(*inputs: INPUT) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def _mouse(flags: int, dx: int = 0, dy: int = 0) -> INPUT:
    return INPUT(INPUT_MOUSE, _U(mi=MOUSEINPUT(dx, dy, 0, flags, 0, None)))


def move_px(sx: int, sy: int) -> None:
    """Move the pointer to a screen pixel."""
    vx, vy = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw, vh = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    nx = round((sx - vx) * 65535 / max(1, vw - 1))
    ny = round((sy - vy) * 65535 / max(1, vh - 1))
    _send(_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny))


def cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def button(down: bool, right: bool = False) -> None:
    if right:
        _send(_mouse(MOUSEEVENTF_RIGHTDOWN if down else MOUSEEVENTF_RIGHTUP))
    else:
        _send(_mouse(MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP))


def notch(up: bool) -> None:
    _send(INPUT(INPUT_MOUSE, _U(mi=MOUSEINPUT(0, 0, 120 if up else (-120 & 0xFFFFFFFF), MOUSEEVENTF_WHEEL, 0, None))))


VK = {"enter": 0x0D, "esc": 0x1B, "space": 0x20, "e": 0x45, **{str(i): 0x30 + i for i in range(10)}}


def key_event(name: str, down: bool) -> None:
    scan = user32.MapVirtualKeyW(VK[name], 0)
    flags = KEYEVENTF_SCANCODE if down else KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP
    _send(INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(0, scan, flags, 0, None))))
