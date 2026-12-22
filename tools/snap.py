"""Save a screenshot of the game window to shots/ (for calibrating screen readers).

    python -m tools.snap [name]
"""

import sys
import time
from pathlib import Path

import cv2

from stsbot.window import find_settled, grab, is_foreground

win = find_settled()
if win is None:
    sys.exit("Slay the Spire 2 is not running (no window of it found).")
if not is_foreground(win):
    sys.exit("The game is not in front, so the picture would show another window. Switch to the game and try again.")
out = Path(__file__).resolve().parent.parent / "shots"
out.mkdir(exist_ok=True)
name = sys.argv[1] if len(sys.argv) > 1 else time.strftime("%Y%m%d_%H%M%S")
path = out / f"{name}.png"
img = grab(win)
cv2.imwrite(str(path), img)
print(f"{win.title!r} {win.width}x{win.height} at ({win.left},{win.top}), picture {img.shape[1]}x{img.shape[0]} -> {path}")
if abs(win.width / win.height - 16 / 9) > 0.01:
    print("The window is not 16:9: the button positions will not fit. Use a 16:9 window, such as 2560x1440.")
