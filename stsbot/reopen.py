"""Load the current room again through the game's own menu, for a screen the bot cannot get past.

    python -m stsbot.reopen      # with the bot stopped: Escape, "Save and Quit", and wait for "Continue"

The run is kept: "Continue" (which the bot presses when it starts) puts it back at the start of the room. The
pause menu has "Give Up" right above "Save and Quit", so only a line that reads exactly as the latter is ever clicked.
Exit code 0: the main menu shows a run to continue, or the run is over anyway; 1: it did not work.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import cv2

from . import inputs
from .pause import pause
from .screen import screen_kind
from .window import bring_to_front, find_game, find_settled, grab

ROOT = Path(__file__).resolve().parent.parent
QUIT = re.compile(r"save\s*(and|&)\s*quit")
MENUS = ("main_menu", "mode_select", "char_select", "game_over")  # nothing to load again: the bot handles these


def quit_line(lines):
    """The "Save and Quit" button, or None unless exactly one line is that and nothing else."""
    found = [l for l in lines if QUIT.fullmatch(l.text.strip().lower())]
    return found[0] if len(found) == 1 else None


def reopen(win, look, press, tries: int = 4, wait: float = 25.0, say=print) -> bool:
    """look() -> (lines, W, H); press(line or "esc", W, H)."""
    for _ in range(tries):
        lines, W, H = look()
        kind = screen_kind(lines, W, H)
        if kind in MENUS:
            say(f"nothing to load again: {kind}")
            return True
        line = quit_line(lines) if kind == "paused" else None
        if line is None:
            if kind == "paused":
                say("the pause menu is open, but Save and Quit was not read")
                return False
            press("esc", W, H)  # closes an open window first, then opens the pause menu
            pause(1.5)
            continue
        say("Save and Quit")
        press(line, W, H)
        end = time.time() + wait
        while time.time() < end:
            pause(1.0)
            lines, W, H = look()
            if screen_kind(lines, W, H) == "main_menu":
                say("at the main menu; the bot continues the run from there")
                return True
        say("the main menu did not come")
        return False
    say("the pause menu did not open")
    return False


def main() -> int:
    from .bot import single_instance
    from .ocr import Ocr
    lock = single_instance()
    if lock is None:
        print("a bot is running; stop it first")
        return 1
    win = find_game()
    if win is None:
        print("Slay the Spire 2 is not running")
        return 1
    bring_to_front(win)
    pause(0.5)
    win = find_settled() or win
    ocr = Ocr()

    def look():
        img = grab(win)
        H, W = img.shape[:2]
        return ocr.read(img), W, H

    def press(what, W, H):
        if what == "esc":
            inputs.key(win, "esc")
        else:
            inputs.click(win, what.center[0] / W, what.center[1] / H)

    shot = time.strftime("reopen_%Y%m%d_%H%M%S.png")
    (ROOT / "shots").mkdir(exist_ok=True)
    cv2.imwrite(str(ROOT / "shots" / shot), grab(win))
    try:
        ok = reopen(win, look, press)
    except inputs.NotInFront as e:
        print(e)
        ok = False
    (ROOT / "logs").mkdir(exist_ok=True)
    with (ROOT / "logs" / time.strftime("%Y%m%d.jsonl")).open("a", encoding="utf-8") as f:
        # A fight may now be played a second time: whoever counts results from the log has to know.
        f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "reopen", "worked": ok, "shot": shot}) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
