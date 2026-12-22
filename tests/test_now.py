"""What the dashboard says the bot is doing (run: python -m tests.test_now). Needs no game and no bot."""

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from stsbot import now

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


T = 1_000_000.0
NO = ("", "", 0.0)


def said(*msgs, ago=2):
    return {"t": T - ago, "pid": 1, "lines": ["09:00:00 " + m for m in msgs]}


def look(says, running=True, state=None, state_ago=600, note=None, runner=NO):
    c = now.tell(running, state or {"state": "playing"}, T - state_ago, says, note, runner, T)
    return c["level"], c["title"]


TURN = "turn 3  HP 55/80 block 0  energy 3/3  hand [Strike(1)]"
check("fighting", look(said(TURN, "  simulator: End turn", "  time: read 1s")), ("ok", "Fighting"))
check("which turn", now.activity([TURN, "  simulator: End turn", "  potion: none"])[1], "Turn 3")
check("reading the map", look(said("route: planning (a fresh act map)", "  reading the whole map; it scrolls"), ), ("wait", "Reading the map"))
check("planning, 40 s", look(said("route: planning (x)", "  1. [35.5] enemy > rest", ago=40)), ("wait", "Planning the route"))
check("the route is chosen", look(said("  1. [35.5] enemy", "route: next enemy (room 1 of 15)")), ("ok", "Choosing the next room"))
check("the review may take two minutes", look(said("game over screen: DEFEAT", "review: reading the run", ago=110))[0], "wait")
check("a long animation in a fight", look(said(TURN, "screen: unknown (not handled yet; waiting)", "  saved shots/a.png", ago=15))[0], "ok")
check("quiet for 60 s", look(said(TURN, ago=60)), ("wait", "Fighting"))
check("quiet for 100 s", look(said(TURN, ago=100)), ("bad", "Stuck?"))
check("trying to get out", look(said("screen: unknown", "  ding: stuck (x)", "unstick 2/6 (x): pressing OK", "  nothing changed")), ("bad", "Stuck"))
check("got out", look(said("unstick 2/6 (x): pressing OK", "  the screen changed: carrying on"))[0], "ok")
check("got out and plays", look(said("unstick 2/6 (x): pressing OK", "  nothing changed", TURN)), ("ok", "Fighting"))
P = {"state": "paused", "why": "game is not the window in front"}
check("paused just now", look(said("paused: game is"), state=P, state_ago=30), ("wait", "Paused"))
check("paused for long", look(said("paused: game is", ago=600), state=P), ("bad", "Paused for 10 minutes"))
check("no messages yet", look(None), ("ok", "Playing"))

END = {"state": "stopped", "why": "Ctrl+C"}
check("stopped by hand", look(said(TURN), False, END), ("off", "Stopped"))
check("installing", look(said(TURN), False, END, note={"t": T - 60, "text": "x"}), ("wait", "Installing a fix"))
check("a fix that never ended", look(said(TURN), False, END, note={"t": T - 3600}), ("bad", "Stopped for a fix"))
check("playing again beats the note", look(said(TURN), note={"t": T - 60}), ("ok", "Fighting"))
check("the watchdog stopped it", look(said(TURN), False, END, runner=("stuck, bot stopped", "no log line", T - 500)), ("bad", "Stuck and stopped"))
check("an old watchdog stop", look(said(TURN), False, END, runner=("stuck, bot stopped", "x", T - 9000)), ("off", "Stopped"))
check("it gave up", look(said(TURN), False, {"state": "stopped", "why": "clicked 3 times"}), ("bad", "Stopped: it needs a look"))
check("all runs played", look(said("started 8 run(s); stopping as asked"), False), ("off", "Finished"))

# ---------- the files
d = Path(tempfile.mkdtemp())
check("nothing there", now.read(True, d)["title"], "Playing")
lines = []
for i in range(60):
    now.add_line(lines, f"turn {i} ", d)
check("only the latest are kept", (len(lines), now.read(True, d)["detail"]), (now.KEEP, "Turn 59"))
old = json.loads((d / now.SAYS_FILE).read_text()) | {"pid": 99999999}
(d / now.SAYS_FILE).write_text(json.dumps(old))
check("messages of a bot that is gone", now.read_says(True, d) is None, sys.platform != "win32")
check("they stay readable after it ended", now.read_says(False, d) is None, False)
(d / now.SAYS_FILE).write_text("{broken")
check("a broken file", now.read(True, d)["level"], "ok")
now.add_line([], "x", d / "missing" / "folder")  # must not raise
(d / now.NOTE_FILE).write_text(json.dumps({"t": time.time(), "text": "new cards"}))
check("the note", now.read(False, d)["detail"], "new cards")
now.clear_note(d)
now.clear_note(d)
check("the note is cleared", (d / now.NOTE_FILE).exists(), False)

print(f"test_now: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
