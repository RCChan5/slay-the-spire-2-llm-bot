"""When the watcher starts the bot again, loads the room again, waits, or ends (run: python -m tests.test_keepgoing)."""

import json
import tempfile
import time
from pathlib import Path

from stsbot import reopen as ro
from stsbot.ocr import Line
from tools import keepgoing as kg
from tools.keepgoing import MIN, Facts, Keeper

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def play(k, minutes, make, start=0.0, step=0.5):
    """What it does, as (minute, action)."""
    out, m = [], start
    while m < start + minutes:
        what, _ = k.look(m * MIN, make(m))
        if what:
            out.append((round(m), what))
        if what == "end":
            break
        m += step
    return out


def busy(m):
    return Facts(lines=[f"10:00:00 turn {int(m)}  HP {int(m * 7) % 80}/80"], floor=int(m / 5))


check("a bot that plays is left alone for hours", play(Keeper(0), 600, busy), [])
gone = lambda m: Facts(running=False, state="playing")
tries = play(Keeper(0), 200, gone)
check("a bot that stopped is started after 6 minutes, three times, then once an hour",
      tries, [(6, "start"), (12, "start"), (18, "start"), (78, "start"), (138, "start"), (198, "start")])
check("with leave to, the room is loaded again from the second try on", [w for _, w in play(Keeper(0, True), 70, gone)],
      ["start", "reopen", "reopen"])
check("it ends when nothing helped for a day", (play(Keeper(0), 3000, gone, step=1)[-1][1],
                                                20 * 60 < play(Keeper(0), 3000, gone, step=1)[-1][0] < 26 * 60), ("end", True))

# stuck: it runs, and says the same things over and over
loop = lambda m: Facts(lines=[f"10:{int(m) % 60:02d}:00 unstick 1/3 (the map screen): pressing Skip [{m:.1f}s]",
                              f"10:{int(m) % 60:02d}:00 route: next monster (room 3 of 15) {m:.2f}"], floor=3)
check("the same messages again and again are nothing new", play(Keeper(0), 12, loop), [(10, "start")])
check("new messages, but the same floor for more than an hour", play(Keeper(0), 80, lambda m: Facts(lines=[f"turn {int(m * 2)}"], floor=9)),
      [(76, "start")])
k = Keeper(0, True)
play(k, 25, loop)
before = k.tries
play(k, 30, busy, start=25)
check("once it moves on, the count starts again", (before, k.tries), (2, 0))

# left alone
check("the Stop button is respected", play(Keeper(0), 600, lambda m: Facts(running=False, state="stopped", why="Stop button")), [])
check("so is a hold, and the clock starts after it", play(Keeper(0), 60, lambda m: Facts(running=False, held=m < 40)), [(46, "start"), (52, "start"), (58, "start")])
check("so is someone at the mouse", play(Keeper(0), 60, lambda m: Facts(state="paused", why="mouse moved", pointer=(m, 0))), [])
check("a pause with nobody there is not", play(Keeper(0), 16, lambda m: Facts(state="paused", why="game is not the window in front")), [(15, "start")])
check("a locked screen is waited for", play(Keeper(0), 600, lambda m: Facts(state="paused", locked=True)), [])

# the end
check("the game was closed", play(Keeper(0), 60, lambda m: Facts(running=m < 5, game=m < 5)), [(16, "end")])
check("a moment without the game's window is not that", play(Keeper(0), 30, lambda m: Facts(**{**busy(m).__dict__, "game": not 5 < m < 9})), [])
check("the disk is full", play(Keeper(0), 10, lambda m: Facts(free_gb=9)), [(0, "end")])
check("macOS took the permissions away", play(Keeper(0), 10, lambda m: Facts(allowed=False)), [(0, "end")])
check("little memory: the model is unloaded, not every ten seconds",
      play(Keeper(0), 30, lambda m: Facts(**{**busy(m).__dict__, "free_memory": 40})), [(0, "memory"), (20, "memory")])
tmp = Path(tempfile.mkdtemp())
(tmp / kg.HOLD).write_text(json.dumps({"until": 1000}))
(tmp / "installing.json").write_text(json.dumps({"t": 2000}))
check("a hold and a note, until they are old", [kg.held(t, tmp) for t in (900, 1100 + kg.NOTE + 2000, 2100)], [True, False, True])

from stsbot import llm

calls, free = [], [40, 40, 55, 70]
llm.unload = lambda: calls.append("unload")
check("the model is unloaded until there is room", (kg.room_to_start(lambda: free.pop(0), lambda s: None), calls, free), (True, ["unload"], []))
check("no room: not started", kg.room_to_start(lambda: 40, lambda s: None), False)
check("room enough: the model stays", (kg.room_to_start(lambda: 80), calls), (True, ["unload"] * 2))

# ---------- loading the room again
W, H = 1867, 1050
ro.pause = lambda s: None
MENU = [("Resume", 0.40), ("Settings", 0.47), ("Give Up", 0.55), ("Save and Quit", 0.62)]
MAIN = [("Continue", 0.5), ("Multiplayer", 0.6), ("Timeline", 0.7), ("Quit", 0.8)]


def lines(rows):
    return [Line(t, (900, int(y * H), 100, 20), 1.0) for t, y in rows]


class Game:
    def __init__(self, menu=MENU, window=False, after=MAIN):
        self.now, self.menu, self.window, self.after, self.pressed = [("Some screen", 0.5)], menu, window, after, []

    def look(self):
        return lines(self.now), W, H

    def press(self, what, w, h):
        self.pressed.append(what if what == "esc" else what.text)
        if what == "esc":
            if self.window:
                self.window = False
            else:
                self.now = self.menu
        elif what.text.lower().startswith("save"):
            self.now = self.after


def reopened(game, **kw):
    return ro.reopen(None, game.look, game.press, say=lambda m: None, **kw), game.pressed


check("Escape, then Save and Quit", reopened(Game()), (True, ["esc", "Save and Quit"]))
check("a window in the way is closed first", reopened(Game(window=True)), (True, ["esc", "esc", "Save and Quit"]))
check("the button not read as it should be: nothing is clicked", reopened(Game([("Resume", 0.4), ("Give Up", 0.55), ("Save and Qult", 0.62)])),
      (False, ["esc"]))
check("two of them: nothing is clicked", ro.quit_line(lines([("Save and Quit", 0.5), ("Save & Quit", 0.6)])), None)
check("a line with both buttons is not it", ro.quit_line(lines([("Give Up Save and Quit", 0.6)])), None)
done = Game()
done.now = MAIN
check("at the main menu already", reopened(done), (True, []))
check("no main menu afterwards", reopened(Game(after=[("Something", 0.5)]), wait=0.01), (False, ["esc", "Save and Quit"]))

print(f"test_keepgoing: {passed} passed, {failed} failed")
