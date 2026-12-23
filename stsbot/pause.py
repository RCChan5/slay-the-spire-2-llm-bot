"""Short waits that last as long as asked.

macOS runs a program that is not in front at background priority and stretches its sleeps: on an M5 Ultra a
sleep of 15 ms took 110 ms, so a mouse move took 1 s instead of 0.13 s. The bot is never in front (the game is),
and none of the usual ways to ask for normal timing helped. So on a Mac the end of a wait is counted down
without sleeping. Windows sleeps as before.
"""

from __future__ import annotations

import sys
import time

LATE = 0.22 if sys.platform == "darwin" else 0.0  # how much later than asked a sleep may end (up to 0.2 measured)


waited = 0.0  # seconds spent in pause() so far, for the bot's timing log


def pause(seconds: float) -> None:
    global waited
    start = time.perf_counter()
    if not LATE:
        time.sleep(seconds)
    else:
        if seconds > LATE:
            time.sleep(seconds - LATE)
        while time.perf_counter() < start + seconds:
            pass
    waited += time.perf_counter() - start
