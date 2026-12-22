"""What the bot is doing right now, in plain words, for the top of the dashboard: playing, a normal pause, or stuck.

The bot keeps its latest messages in data/bot_says.json (Bot.say). `read()` turns them, its state file and the
notes around it into one card: {"level", "title", "detail", "quiet"}. Levels: ok (playing), wait (a normal
pause), bad (needs a look), off (not running). Quiet is how many seconds ago the bot last said something.

Whoever stops the bot to change its code says so first, and the page then shows "Installing a fix":

    python -m stsbot.now --installing "short text"    before stopping it
    python -m stsbot.now --done                       if it will not be started again

Starting the bot clears the note by itself.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"
SAYS_FILE = "bot_says.json"
NOTE_FILE = "installing.json"
RUNNER_FILE = "ten_runs_status.txt"  # written by the script that plays the ten runs, when it is in use
KEEP = 40
INSTALL_SECS = 15 * 60  # a fix that takes longer than this has probably gone wrong
PAUSE_SECS = 3 * 60  # a pause longer than this needs someone
QUIET, STUCK = 45, 90  # seconds without a message; in 12 logged sessions playing never took more than 30

SCREENS = {"unknown": "Waiting for the screen to settle", "enemy_turn": "Enemy's turn", "map": "Looking at the map",
           "rest": "At a campfire", "campfire": "At a campfire", "shop": "In the shop", "reward": "Taking the rewards",
           "event": "At an event", "treasure": "Opening a treasure chest"}
# How a message starts -> what it means, and how many seconds of silence are normal after it (None: the usual).
MEANS = [
    (r"reading the whole map|whole map:|map: a fresh map|the routes end", "Reading the map", 90),
    (r"route: planning|\d+\. \[|the planned .* planning again", "Planning the route", 90),
    (r"game over screen|review|lesson:", "The run ended; writing down what it learned", 150),
    (r"main menu|mode: |character: |new run|started \d+", "Starting a run", None),
    (r"found ", "Getting ready to play", 90),  # the model loads: up to about 30 s
    (r"(Neow|ancient|event)\b", "Choosing at an event", None),
    (r"map: a new act", "Starting a new act", None),
    (r"map: |route: |clicked the map", "Choosing the next room", None),
    (r"campfire", "At a campfire", None),
    (r"shop|buy |bought |remove:", "In the shop", None),
    (r"treasure", "Opening a treasure chest", None),
    (r"proceed", "Moving on", None),
    (r"loot|card choice|deck select|upgrade", "Taking the rewards", None),
    (r"deck: |deck view", "Checking its deck", None),
    (r"fight choice|pile choice|enemy: ", "Fighting", None),
]


def add_line(lines: list[str], msg: str, data: Path | None = None) -> None:
    """Keep the bot's latest messages where the dashboard finds them, wherever its log goes."""
    lines.append(f"{time.strftime('%H:%M:%S')} {msg}")
    del lines[:-KEEP]
    folder = data or DATA
    try:
        folder.mkdir(exist_ok=True)
        tmp = folder / (SAYS_FILE + ".tmp")
        tmp.write_text(json.dumps({"t": time.time(), "pid": os.getpid(), "lines": lines}), encoding="utf-8")
        tmp.replace(folder / SAYS_FILE)
    except OSError:
        pass  # only a view; it never stops the bot


def card(level: str, title: str, detail: str = "", quiet: int | None = None) -> dict:
    return {"level": level, "title": title, "detail": detail, "quiet": quiet}


def pause_reason(why: str) -> str:
    if "window in front" in why or "NotInFront" in why:
        return "Something is in front of the game on the Mac, such as a pop-up. It goes on once the game is in front."
    if "mouse" in why:
        return "Someone moved the mouse. It goes on once the mouse has been still for a few seconds."
    return why


def activity(messages: list[str]) -> tuple[str, str, int]:
    """(title, detail, seconds of silence that are normal) from the latest messages, oldest first."""
    for m in reversed(messages):
        text = m.strip()
        if t := re.match(r"turn (\d+)\b", text):
            return "Fighting", f"Turn {t[1]}", STUCK
        if s := re.match(r"screen: (\w+)", text):
            return SCREENS.get(s[1], "Playing"), "", STUCK
        for pattern, title, secs in MEANS:
            if re.match(pattern, text):
                return title, "", secs or STUCK
    return "Playing", "", STUCK


def trouble(messages: list[str]) -> str | None:
    """What it is stuck on, if its latest messages say so and nothing has moved since."""
    for m in reversed(messages):
        text = m.strip()
        if t := re.match(r"unstick (\d+)/(\d+)", text):
            return f"It is trying to get out by itself: try {t[1]} of {t[2]}."
        if re.match(r"ding: stuck|this screen needs you", text):
            return "The screen has not changed for a while."
        if not re.match(r"nothing changed|saved shots/|screen: unknown", text):
            return None
    return None


def tell(running: bool, state: dict, state_t: float, says: dict | None, note: dict | None, runner: tuple[str, str, float],
         now: float) -> dict:
    """The card, from what the files say. `runner` is (state, reason, file time) of the ten-runs script."""
    messages = [l[9:] for l in (says or {}).get("lines", [])]
    if not running:
        if note:
            age = now - note.get("t", 0)
            if age < INSTALL_SECS:
                return card("wait", "Installing a fix", note.get("text", "") or "It starts again by itself in a minute or two.")
            return card("bad", "Stopped for a fix", f"That was {age / 60:.0f} minutes ago, longer than it should take.")
        if runner[0].startswith("stuck") and runner[2] >= state_t - 5:
            return card("bad", "Stuck and stopped", runner[1])
        why = state.get("why", "") if state.get("state") == "stopped" else ""
        if why and why not in ("Ctrl+C", "Stop button"):
            return card("bad", "Stopped: it needs a look", why)
        if messages and "stopping as asked" in messages[-1]:
            return card("off", "Finished", "It played all the runs it was asked to.")
        return card("off", "Stopped", "The bot is not running.")

    if says is None:
        return card("ok", "Playing")
    quiet = max(0, round(now - says["t"]))
    if state.get("state") == "paused":
        reason = pause_reason(state.get("why", ""))
        if now - state_t > PAUSE_SECS:
            return card("bad", f"Paused for {(now - state_t) / 60:.0f} minutes", reason, quiet)
        return card("wait", "Paused", reason, quiet)
    if messages and messages[-1].startswith("the game is paused"):
        return card("wait", "The game's pause menu is open", "Press Resume in the game and the bot goes on.", quiet)
    if stuck := trouble(messages):
        return card("bad", "Stuck", stuck, quiet)
    title, detail, normal = activity(messages)
    if quiet > normal:
        return card("bad", "Stuck?", f"Nothing has happened for {quiet} seconds. Last: {title.lower()}.", quiet)
    if normal > STUCK or title in ("Reading the map", "Planning the route", "Getting ready to play"):
        return card("wait", title, "A normal pause: " + ("up to two minutes." if normal > STUCK else "up to 45 seconds."), quiet)
    if quiet > QUIET:
        return card("wait", title, f"Quiet for {quiet} seconds, longer than usual.", quiet)
    return card("ok", title, detail, quiet)


def _json(path: Path) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _time(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def read_says(running: bool, data: Path | None = None) -> dict | None:
    """The bot's latest messages; None when they are missing or left by a bot that is gone while another plays."""
    says = _json((data or DATA) / SAYS_FILE)
    if says is None or not isinstance(says.get("t"), (int, float)) or not isinstance(says.get("lines"), list):
        return None
    if running and sys.platform != "win32":
        try:
            if isinstance(says.get("pid"), int) and says["pid"] > 1:
                os.kill(says["pid"], 0)  # signal 0 only asks whether it exists
        except ProcessLookupError:
            return None
        except OSError:
            pass
    return says


def read(running: bool, data: Path | None = None) -> dict:
    data = data or DATA
    fields = {}
    try:
        for line in (data / RUNNER_FILE).read_text(encoding="utf-8").splitlines()[:4]:
            k, _, v = line.partition(": ")
            fields[k] = v.strip()
    except (OSError, ValueError):
        pass
    state_file = data / "bot_state.json"
    return tell(running, _json(state_file) or {}, _time(state_file), read_says(running, data), _json(data / NOTE_FILE),
                (fields.get("state", ""), fields.get("reason", "").strip("-"), _time(data / RUNNER_FILE)), time.time())


def clear_note(data: Path | None = None) -> None:
    try:
        ((data or DATA) / NOTE_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def main():
    if sys.argv[1:2] == ["--installing"]:
        DATA.mkdir(exist_ok=True)
        (DATA / NOTE_FILE).write_text(json.dumps({"t": time.time(), "text": " ".join(sys.argv[2:])}), encoding="utf-8")
    elif sys.argv[1:] == ["--done"]:
        clear_note()
    elif sys.argv[1:]:
        sys.exit(__doc__)
    else:
        from .dashboard import bot_running
        print(json.dumps(read(bot_running()), indent=1))


if __name__ == "__main__":
    main()
