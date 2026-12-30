"""Keep the bot playing while nobody is there to help it (user's request, 2026-12-22: "If I run out of tokens just
keep running the bot to collect data").

    python -m tools.keepgoing              # watch, in a process of its own; it returns at once
    python -m tools.keepgoing --hold 40    # someone is at work on the bot: leave it alone for 40 minutes
    python -m tools.keepgoing --end        # stop watching (the bot itself plays on)
    python -m tools.keepgoing --status     # what it did last

It starts the bot again when it has stopped, also when it has played the runs it was asked to, and helps when nothing
new has happened for a while. A run that is still stuck after 15 minutes is written down in stuck_runs/ and given up, and
a fresh one starts (the user's rule, see stsbot/giveup.py). Only a run that is surely a solo one is given up; any other is
written down, and the bot is started again. Stuck means: the bot was started again, and since then
floor, HP, gold and the enemies' HP are the same. A pause, a hold, a locked screen, a bot that
crashes or low memory is not a stuck run. If a fresh run gets stuck at once too, the fault is hardly in the run: then it
gives up at most one an hour. It leaves the bot alone

- after the dashboard's Stop button or Ctrl+C, until someone starts the bot again,
- while someone moves the mouse, and while the screen is locked,
- during a --hold, or while "installing a fix" is on the dashboard (python -m stsbot.now --installing).

After a crash of the game it waits up to 12 hours for someone to open it again, and then goes on.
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
QUIET = 8 * MIN  # it runs, but nothing new has happened; an answer or a map takes 2 minutes at most
SAME_FLOOR = 75 * MIN  # new messages, but still the same floor: the longest boss fight took 15 minutes
STUCK = 15 * MIN  # without any progress: the run is given up (user's rule)
NO_PROGRESS = 10 * MIN  # the bot talks, but floor, gold and everyone's HP stay the same
AT_LEAST = 5 * MIN  # what the bot gets after it was started again, before its run is given up
AWAY = 15 * MIN  # paused, and the mouse has not moved for this long: nobody is there
NEXT = 60 * MIN  # between two tries once the first ones did not help
TRIES = 24  # in a row without anything new, then it ends
NOTE = 30 * MIN  # an "installing a fix" older than this was left behind
GAME_GONE = 10 * MIN  # someone closed it
CRASHED = 12 * 60 * MIN  # it closed by itself (run 13): wait for it to be opened again, and play on if it is the bot's run
WEEK = 7 * 24 * 60 * MIN
DISK_GB = 15.0  # free
# Percent free. The user's other programs (Aito, a virtual machine) need some too: 26% was fine without any swapping.
MEMORY, TO_START = 10.0, 55.0  # % free: below the first (the user's number, 2026-12-29) it is stopped; it starts only above the second
TOO_LITTLE = 5.0  # the bot is stopped even in the middle of a fight
MEMORY_AGAIN = 20 * MIN
REVIEW = 8 * MIN  # a review takes 1 to 3 minutes
NO_NEWS = re.compile(r"unstick|nothing changed|ding|saved shots/|screen: |paused|stopped|the screen changed|found |main menu|"
                     r"note: |review|game over|mode: |character: |this screen needs|the game is paused|status icon|enemy: ")
TROUBLE = re.compile(r"unstick|ding: stuck|this screen needs you|stopped: .*(did not|go away|not getting)")
BOT = ["-u", "-m", "stsbot", "--play", "--no-draw", "--no-route-line"]  # without --runs: it goes on after every run


@dataclass
class Facts:
    """One look at the machine."""
    running: bool = True
    state: str = "playing"  # data/bot_state.json
    why: str = ""
    lines: list = field(default_factory=list)  # the bot's latest messages
    floor: int = 0
    run: tuple = ()  # HP and gold: a change is progress
    pointer: tuple = (0, 0)
    game: bool = True
    crashed: bool = False  # the game is gone, and macOS has written a report about it
    held: bool = False
    locked: bool = False
    allowed: bool = True  # macOS lets this process see the screen and use the mouse
    free_gb: float = 999.0
    free_memory: float = 100.0
    reviewing: bool = False  # the lessons of the run that ended are being written


def fight_state(text: str) -> tuple | None:
    """The enemies' HP from a line like "turn 3  HP 60/80 ... enemies [12/40 intent 5]"; None for other lines. The hand and
    the turn are left out: in a loop that moved cards about both seemed to go on (run 6 of 2026-12-22, stuck for an hour)."""
    return tuple(re.findall(r"(\d+)/\d+", text.partition("enemies [")[2])) or None if re.match(r"turn \d", text) else None


class Keeper:
    """Decides; does nothing itself."""

    def __init__(self, now: float):
        self.begun = self.news = self.moved = self.floor_since = self.progress = now
        self.stopped = self.gone = self.memory = None
        self.crashed = self.returned = False  # returned: after a crash, and the bot has not played since
        self.tries, self.last_try = 0, float("-inf")
        self.floor, self.pointer = None, None
        self.seen: deque = deque(maxlen=400)
        self.turns: deque = deque(maxlen=60)
        self.run = None
        self.given_up: float | None = None  # when the last run was given up, until the next one has got somewhere

    def look(self, now: float, f: Facts) -> tuple[str, str]:
        """(what to do, why): "" nothing, "start" the bot again, "give up" the run first, "memory", "end"."""
        moved_on = (f.floor, f.run) != self.run and self.run is not None
        self.run = (f.floor, f.run)
        for line in f.lines:
            text = re.sub(r"\d+\.\d+|^\d\d:\d\d:\d\d ", "", line).strip()  # times differ in a loop, the rest does not
            # Damage done in a fight is progress (HP lost is, too). Other words can differ each time in a loop.
            # Right after a start the same turn may just be read a little differently.
            if (t := fight_state(text)) and t not in self.turns:
                self.turns.append(t)
                moved_on |= now - self.last_try > 3 * MIN
            if text not in self.seen:
                self.seen.append(text)
                if not NO_NEWS.match(text):
                    self.news = now
        if moved_on:
            self.progress, self.tries = now, 0
            if (f.floor or 0) > 2:
                self.given_up = None
        if f.floor != self.floor:
            self.floor, self.floor_since = f.floor, now
        if f.pointer != self.pointer:
            self.pointer, self.moved = f.pointer, now
        self.stopped = None if f.running else self.stopped or now
        self.gone = None if f.game else self.gone or now
        self.returned = (self.returned or self.crashed and f.game) and not f.running
        self.crashed = not f.game and (self.crashed or f.crashed)

        if now - self.begun > WEEK:
            return "end", "a week is over"
        if f.free_gb < DISK_GB:
            return "end", f"only {f.free_gb:.0f} GB of disk left"
        if not f.allowed:
            return "end", "macOS no longer lets it see the screen or use the mouse"
        by_hand = f.why in ("Stop button", "Ctrl+C") and not f.running
        if f.held or by_hand or f.locked:  # start the clocks again afterwards
            self.news = self.floor_since = self.progress = now
            self.stopped = None if f.running else now
            return "", ""
        if self.gone:
            self.news = self.floor_since = self.progress = now
            self.stopped = None if f.running else now
            if now - self.gone > (CRASHED if self.crashed else GAME_GONE):
                return "end", "the game is closed"
            return "", ""
        fighting = f.running and any(re.match(r"(\d\d:\d\d:\d\d )?turn \d", l) for l in f.lines[-6:])
        if f.free_memory < (TOO_LITTLE if fighting or f.running and f.reviewing else MEMORY) and (self.memory is None or now - self.memory > MEMORY_AGAIN):
            self.memory = self.progress = now
            return "memory", f"only {f.free_memory:.0f}% of memory free"
        if f.running and f.state == "paused":
            if now - self.moved < AWAY:
                self.news = self.floor_since = self.progress = now
                return "", ""
            self.progress = now  # something is in front of the game: that is not the run's fault
            why = f"paused for long and nobody is there ({f.why})"
        elif (now - self.progress >= STUCK and self.tries and now - self.last_try >= AT_LEAST
              and (self.given_up is None or now - self.given_up >= NEXT)
              and (f.running or now - self.moved >= STOPPED)  # someone at the mouse, with the bot stopped
              and (f.running or f.why.startswith("watchdog") or any(TROUBLE.search(l) for l in f.lines[-15:]))):
            self.given_up = self.last_try = self.news = self.floor_since = self.progress = self.moved = now
            self.stopped, self.tries = None if f.running else now, 0
            return "give up", f"floor {f.floor}: no progress for 15 minutes, also after a new start of the bot"
        elif not f.running:
            if now - self.stopped < STOPPED or now - self.moved < STOPPED:
                return "", ""
            why = "the bot had stopped" + (f" ({f.why})" if f.why else "")
        elif now - self.news > QUIET:
            why = f"nothing new for {(now - self.news) / MIN:.0f} minutes"
        elif now - self.progress > NO_PROGRESS and now - self.last_try > QUIET:
            why = f"no progress for {(now - self.progress) / MIN:.0f} minutes"
        elif now - self.floor_since > SAME_FLOOR:
            why = f"still floor {f.floor} after {(now - self.floor_since) / MIN:.0f} minutes"
        else:
            return "", ""
        if self.tries >= 3 and now - self.last_try < NEXT:
            return "", ""
        if self.tries >= TRIES:
            return "end", "nothing helped for a day: " + why
        self.tries += 1
        self.last_try = self.news = self.floor_since = self.moved = now
        self.stopped = None if f.running else now
        return "start", why

    def result(self, now: float, what: str) -> None:
        """How it went (see do)."""
        if what == "not given up":  # try again in an hour, and only start the bot until then
            self.tries, self.last_try, self.given_up = 3, now, now
        elif what == "not ours":  # the user plays: look again in an hour
            self.tries, self.last_try, self.progress = 3, now, now
        elif what == "no memory":  # not the run's fault: its 15 minutes begin when the bot plays
            self.tries, self.progress = 0, now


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
    state, run = _json(DATA / "bot_state.json"), _json(DATA / "run.json")
    try:
        pointer = tuple(inputs.cursor_pos())
    except Exception:
        pointer = (0, 0)
    game = find_game() is not None
    if not game and sys.platform == "darwin":  # on another desktop its window is not in the list
        from stsbot.window_mac import is_game_name
        game = any(is_game_name(p.info["name"]) for p in psutil.process_iter(["name"]))
    crashed = not game and sys.platform == "darwin" and crash_report(now)
    locked, allowed = mac_session() if sys.platform == "darwin" else (False, True)
    return Facts(running, state.get("state", ""), state.get("why", ""), (read_says(running) or {}).get("lines", []),
                 run.get("floor") or 0, (run.get("hp"), run.get("gold")), pointer, game, crashed, held(now), locked, allowed,
                 shutil.disk_usage(ROOT).free / 1e9, free_memory(), now - (run.get("review_at") or 0) < REVIEW)


def crash_report(now: float, folder: Path = Path.home() / "Library/Logs/DiagnosticReports") -> bool:
    """macOS wrote a report about a crash of the game in the last 15 minutes."""
    from stsbot.window_mac import is_game_name
    try:
        return any(is_game_name(re.split(r"[-_]\d{4}-", p.name)[0]) and now - p.stat().st_mtime < 15 * MIN
                   for p in folder.glob("*.ips"))
    except OSError:
        return False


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
    """Percent. On a Mac psutil counts what the system could give back at once as used: 36 where macOS itself said 70."""
    if sys.platform == "darwin":
        r = subprocess.run(["/usr/sbin/sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True, timeout=5)
        if r.stdout.strip().isdigit():
            return float(r.stdout)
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


def own_run() -> bool:
    """The game shows the main menu or the solo run the bot began, not a run of the user's."""
    from stsbot import solo
    from stsbot.ocr import Ocr
    from stsbot.run import read_top_bar
    from stsbot.screen import screen_kind
    from stsbot.window import find_game, grab
    win = find_game()
    if win is None:
        return False
    img = grab(win)
    H, W = img.shape[:2]
    lines = Ocr().read(img)
    return screen_kind(lines, W, H) == "main_menu" or not solo.why_not(lines, read_top_bar(lines, W, H))


def do(what: str, why: str) -> str:
    """"" if it worked, "not given up" if the game did not go along, "no memory" if the bot could not be started."""
    stop_bot()
    result = ""
    if what == "give up":
        r = subprocess.run([sys.executable, "-m", "stsbot.giveup", why], cwd=str(ROOT), capture_output=True, text=True, timeout=240)
        say("  " + (r.stdout.strip().replace("\n", "; ") or r.stderr.strip()[-300:]))
        result = "" if r.returncode == 0 else "not given up"
    if not room_to_start():
        say(f"  only {free_memory():.0f}% of memory free; not started, trying again later")
        return result or "no memory"
    start_bot()
    return result


def watch() -> None:
    awake = None
    if sys.platform == "darwin":
        import os
        awake = subprocess.Popen(["caffeinate", "-dims", "-w", str(os.getpid())])
    k = Keeper(time.time())
    say("watching")
    errors = 0
    try:
        while not (DATA / END).exists() and errors < 100:
            now = time.time()
            try:
                what, why = k.look(now, facts(now))
                if what:
                    say(f"{what}: {why}")
                if what == "end":
                    from stsbot import llm
                    llm.unload()  # the user closed the game: Ollama would hold the model for another 30 minutes
                    return
                if what in ("start", "give up") and k.returned and not own_run():
                    say("  the game was opened again after its crash, but it does not show the bot's own run; left alone")
                    k.result(time.time(), "not ours")
                elif what:
                    k.result(time.time(), do(what, why))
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
        watch()
        del lock
    else:
        log = (LOGS / "keepgoing_errors.txt").open("a", encoding="utf-8")
        subprocess.Popen([sys.executable, "-u", "-m", "tools.keepgoing", "--here"], cwd=str(ROOT), stdout=log,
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
