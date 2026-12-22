"""Keep the bot playing while nobody is there to help it (user's request, 2026-12-22: "If I run out of tokens just
keep running the bot to collect data").

    python -m tools.keepgoing              # watch, in a process of its own; it returns at once
    python -m tools.keepgoing --hold 40    # someone is at work on the bot: leave it alone for 40 minutes
    python -m tools.keepgoing --end        # stop watching (the bot itself plays on)
    python -m tools.keepgoing --status     # what it did last

It starts the bot again when it has stopped, also when it has played the runs it was asked to, and helps when nothing
new has happened for a while: three tries, then one an hour. A try starts the bot again; with --reopen, all but the first
also load the room again through the game's menu (stsbot/reopen.py). It never gives up a run. It leaves the bot alone

- after the dashboard's Stop button or Ctrl+C, until someone starts the bot again,
- while someone moves the mouse, and while the screen is locked,
- during a --hold, or while "installing a fix" is on the dashboard (python -m stsbot.now --installing).

It ends by itself when the game has been closed, the disk is nearly full, macOS takes its permissions away, nothing has
helped for a day, or after a week.
Macs only stay awake for it (caffeinate); it changes no setting. Its log is logs/keepgoing.txt.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA, LOGS = ROOT / "data", ROOT / "logs"
HOLD, END, STATUS = "keepgoing_hold.json", "keepgoing_end", "keepgoing.json"

MIN = 60.0
STOPPED = 6 * MIN  # the bot is not running: someone may be about to start it
QUIET = 10 * MIN  # it runs, but nothing new has happened; an answer or a map takes 2 minutes at most
SAME_FLOOR = 75 * MIN  # new messages, but still the same floor: the longest boss fight took 15 minutes
AWAY = 15 * MIN  # paused, and the mouse has not moved for this long: nobody is there
NEXT = 60 * MIN  # between two tries once the first ones did not help
TRIES = 24  # in a row without anything new, then it ends
NOTE = 30 * MIN  # an "installing a fix" older than this was left behind
GAME_GONE = 10 * MIN
WEEK = 7 * 24 * 60 * MIN
DISK_GB = 15.0  # free
MEMORY, TO_START = 50.0, 60.0  # percent free: below the first the bot is stopped, and it is started only above the second
MEMORY_AGAIN = 20 * MIN
NO_NEWS = re.compile(r"unstick|nothing changed|ding|saved shots/|screen: |paused|stopped|the screen changed|found |main menu|"
                     r"note: |this screen needs|the game is paused|status icon|enemy: ")
BOT = ["-u", "-m", "stsbot", "--play", "--no-draw", "--no-route-line"]  # without --runs: it goes on after every run


@dataclass
class Facts:
    """One look at the machine."""
    running: bool = True
    state: str = "playing"  # data/bot_state.json
    why: str = ""
    lines: list = field(default_factory=list)  # the bot's latest messages
    floor: int = 0
    pointer: tuple = (0, 0)
    game: bool = True
    held: bool = False
    locked: bool = False
    allowed: bool = True  # macOS lets this process see the screen and use the mouse
    free_gb: float = 999.0
    free_memory: float = 100.0


class Keeper:
    """Decides; does nothing itself."""

    def __init__(self, now: float, may_reopen: bool = False):
        self.begun = self.news = self.moved = self.floor_since = now
        self.stopped = self.gone = self.memory = None
        self.tries, self.last_try = 0, 0.0
        self.floor, self.pointer = None, None
        self.seen: deque = deque(maxlen=400)
        self.may_reopen = may_reopen

    def look(self, now: float, f: Facts) -> tuple[str, str]:
        """(what to do, why): "" nothing, "start" the bot again, "reopen" the room first, "memory", "end"."""
        for line in f.lines:
            text = re.sub(r"\d+\.\d+|^\d\d:\d\d:\d\d ", "", line).strip()  # times differ in a loop, the rest does not
            if text not in self.seen:
                self.seen.append(text)
                if not NO_NEWS.match(text):
                    self.news = now
                    if now - self.last_try > 3 * MIN:  # not just the messages of a bot that starts
                        self.tries = 0
        if f.floor != self.floor:
            self.floor, self.floor_since = f.floor, now
        if f.pointer != self.pointer:
            self.pointer, self.moved = f.pointer, now
        self.stopped = None if f.running else self.stopped or now
        self.gone = None if f.game else self.gone or now

        if now - self.begun > WEEK:
            return "end", "a week is over"
        if f.free_gb < DISK_GB:
            return "end", f"only {f.free_gb:.0f} GB of disk left"
        if not f.allowed:
            return "end", "macOS no longer lets it see the screen or use the mouse"
        by_hand = f.why in ("Stop button", "Ctrl+C") and not f.running
        if f.held or by_hand or f.locked:  # start the clocks again afterwards
            self.news = self.floor_since = now
            self.stopped = None if f.running else now
            return "", ""
        if self.gone:
            return ("end", "the game is closed") if now - self.gone > GAME_GONE else ("", "")
        if f.free_memory < MEMORY and (self.memory is None or now - self.memory > MEMORY_AGAIN):
            self.memory = now
            return "memory", f"only {f.free_memory:.0f}% of memory free"
        if f.running and f.state == "paused":
            if now - self.moved < AWAY:
                self.news = self.floor_since = now
                return "", ""
            why = f"paused for long and nobody is there ({f.why})"
        elif not f.running:
            if now - self.stopped < STOPPED or now - self.moved < STOPPED:
                return "", ""
            why = "the bot had stopped" + (f" ({f.why})" if f.why else "")
        elif now - self.news > QUIET:
            why = f"nothing new for {(now - self.news) / MIN:.0f} minutes"
        elif now - self.floor_since > SAME_FLOOR:
            why = f"still floor {f.floor} after {(now - self.floor_since) / MIN:.0f} minutes"
        else:
            return "", ""
        if self.tries >= 3 and now - self.last_try < NEXT:
            return "", ""
        if self.tries >= TRIES:
            return "end", "nothing helped for a day: " + why
        do = "reopen" if self.tries and self.may_reopen else "start"
        self.tries += 1
        self.last_try = self.news = self.floor_since = self.moved = now
        self.stopped = None if f.running else now
        return do, why


# ---------- the machine
def _json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def held(now: float, data: Path = DATA) -> bool:
    until = _json(data / HOLD).get("until")
    note = _json(data / "installing.json").get("t")
    return (isinstance(until, (int, float)) and now < until) or (isinstance(note, (int, float)) and now - note < NOTE)


def facts(now: float) -> Facts:
    import psutil
    from stsbot import inputs
    from stsbot.now import read_says
    from stsbot.dashboard import bot_running
    from stsbot.window import find_game
    running = bot_running()
    state = _json(DATA / "bot_state.json")
    try:
        pointer = tuple(inputs.cursor_pos())
    except Exception:
        pointer = (0, 0)
    game = find_game() is not None
    if not game and sys.platform == "darwin":  # on another desktop its window is not in the list
        from stsbot.window_mac import is_game_name
        game = any(is_game_name(p.info["name"]) for p in psutil.process_iter(["name"]))
    locked, allowed = mac_session() if sys.platform == "darwin" else (False, True)
    return Facts(running, state.get("state", ""), state.get("why", ""), (read_says(running) or {}).get("lines", []),
                 _json(DATA / "run.json").get("floor") or 0, pointer, game, held(now), locked, allowed,
                 shutil.disk_usage(ROOT).free / 1e9, free_memory())


def mac_session() -> tuple[bool, bool]:
    """(the screen is locked, this process may see the screen and use the mouse); asks without any prompt."""
    from stsbot.window_mac import frameworks
    Q, _ = frameworks()
    session = Q.CGSessionCopyCurrentDictionary() or {}
    return bool(session.get("CGSSessionScreenIsLocked")), bool(Q.CGPreflightScreenCaptureAccess() and Q.CGPreflightPostEventAccess())


def say(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    LOGS.mkdir(exist_ok=True)
    with (LOGS / "keepgoing.txt").open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    DATA.mkdir(exist_ok=True)
    (DATA / STATUS).write_text(json.dumps({"t": time.time(), "last": line}), encoding="utf-8")


def stop_bot() -> None:
    subprocess.run([sys.executable, "-m", "tools.stop"], cwd=str(ROOT), capture_output=True)


def start_bot() -> None:
    with (LOGS / time.strftime("keepgoing_bot_%Y%m%d.txt")).open("a", encoding="utf-8") as log:
        subprocess.Popen([sys.executable, *BOT], cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=sys.platform != "win32")


def free_memory() -> float:
    import psutil
    v = psutil.virtual_memory()
    return 100 * v.available / v.total


def room_to_start(free=free_memory, sleep=time.sleep) -> bool:
    """Whether there is memory for the model; what it holds now is given back first if there is not."""
    from stsbot import llm
    if free() >= TO_START:
        return True
    llm.unload()
    for _ in range(12):  # the system takes a while to count it as free
        sleep(5)
        if free() >= TO_START:
            return True
    return False


def do(what: str) -> None:
    stop_bot()
    if what == "reopen":
        r = subprocess.run([sys.executable, "-m", "stsbot.reopen"], cwd=str(ROOT), capture_output=True, text=True, timeout=180)
        say("  " + (r.stdout.strip().replace("\n", "; ") or r.stderr.strip()[-300:]))
    if not room_to_start():
        say(f"  only {free_memory():.0f}% of memory free; not started, trying again later")
        return
    start_bot()


def watch(may_reopen: bool = False) -> None:
    awake = None
    if sys.platform == "darwin":
        import os
        awake = subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())])
    k = Keeper(time.time(), may_reopen)
    say("watching" + (", may load a room again" if may_reopen else ""))
    errors = 0
    try:
        while not (DATA / END).exists() and errors < 100:
            now = time.time()
            try:
                what, why = k.look(now, facts(now))
                if what:
                    say(f"{what}: {why}")
                if what == "end":
                    return
                if what:
                    do(what)
                errors = 0
            except Exception as e:  # one failed look must not end the night
                errors += 1
                say(f"error: {type(e).__name__}: {e}")
                time.sleep(60)
            time.sleep(10)
        say("ended as asked" if errors < 100 else "end: every look fails")
    finally:
        if awake is not None:
            awake.terminate()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="keepgoing", description="keep the bot playing while nobody is there")
    ap.add_argument("--hold", type=float, metavar="MINUTES", help="leave the bot alone for so long (0: no longer)")
    ap.add_argument("--end", action="store_true", help="stop watching; the bot plays on")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--here", action="store_true", help="watch in this window instead of in the background")
    ap.add_argument("--reopen", action="store_true", help="may load a stuck room again with Save and Quit and Continue")
    a = ap.parse_args(argv)
    DATA.mkdir(exist_ok=True)
    LOGS.mkdir(exist_ok=True)
    if a.hold is not None:
        (DATA / HOLD).write_text(json.dumps({"until": time.time() + a.hold * MIN}), encoding="utf-8")
    elif a.end:
        (DATA / END).write_text("", encoding="utf-8")
    elif a.status:
        print(_json(DATA / STATUS).get("last", "it has not run yet"))
    elif a.here:
        if (lock := one_watcher()) is None:
            sys.exit("it is watching already")
        (DATA / END).unlink(missing_ok=True)
        watch(a.reopen)
        del lock
    else:
        log = (LOGS / "keepgoing_errors.txt").open("a", encoding="utf-8")
        subprocess.Popen([sys.executable, "-u", "-m", "tools.keepgoing", "--here", *["--reopen"] * a.reopen], cwd=str(ROOT), stdout=log,
                         stderr=log, stdin=subprocess.DEVNULL, start_new_session=sys.platform != "win32")
        print("watching; its log is logs/keepgoing.txt")


def one_watcher():
    """A lock that ends with the process; None if another one watches."""
    f = (DATA / "keepgoing.lock").open("w")
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


if __name__ == "__main__":
    main()
