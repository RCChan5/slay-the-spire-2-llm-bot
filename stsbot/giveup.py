"""Give up a run that is stuck, after writing down everything needed to fix the cause later (user's request,
2026-12-22: "If a run is stuck for 15 min log what happened so you can fix it later and start a fresh run").

    python -m stsbot.giveup "nothing new for 15 minutes"     # with the bot stopped; tools.keepgoing does this

A folder in stuck_runs/ gets the picture, the words on it, the bot's latest messages, what was tried and the run as it was;
stuck_runs/list.jsonl gets a line for each. Then: Escape, "Give Up", and the question that follows is confirmed. This
cannot be undone, so only a line that reads exactly like the button is clicked, and nothing at all if any step looks
different from what is expected. (Seen on 2026-12-22: "Are you sure?", "Abandoning the game will result in a loss.",
"No" and "Yes".) Only a run that is surely a solo one is given up (stsbot/solo.py): a co-op run would end for everybody.
It is written down all the same. Exit code 0: the run is over; 1: it is not, and nothing was given up.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import cv2

from . import inputs, livelog, solo
from .pause import pause
from .run import read_top_bar
from .screen import screen_kind
from .window import bring_to_front, find_game, find_settled, grab

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "stuck_runs"
OVER = ("main_menu", "mode_select", "char_select", "game_over")
YES = {"yes", "confirm"}


def only(lines, words: set[str]):
    """The one line that is exactly one of these words, or None if there is none or more than one."""
    found = [l for l in lines if l.text.strip().lower().rstrip("?!.") in words]
    return found[0] if len(found) == 1 else None


def give_up(look, press, tries: int = 4, wait: float = 25.0, say=print) -> bool:
    """look() -> (lines, W, H); press(line or "esc")."""
    for _ in range(tries):
        lines, W, H = look()
        kind = screen_kind(lines, W, H)
        if kind in OVER:
            say(f"the run is not on screen any more: {kind}")
            return True
        if kind == "paused":
            break
        press("esc")  # closes an open window first, then opens the pause menu
        pause(1.5)
    else:
        say("the pause menu did not open")
        return False
    if any(solo.TEAM.search(l.text) for l in lines):
        say("the pause menu speaks of other players: not given up")
        press("esc")
        return False
    button = only(lines, {"give up"})
    if button is None:
        say("the pause menu is open, but Give Up was not read")
        return False
    press(button)
    pause(1.5)
    lines, W, H = look()
    if screen_kind(lines, W, H) not in OVER:
        yes = only(lines, YES)
        if yes is None:
            say("no Yes or Confirm read after Give Up: " + " | ".join(l.text for l in lines)[:300])
            press("esc")
            return False
        press(yes)
    end = time.time() + wait
    while True:
        pause(1.0)
        lines, W, H = look()
        if screen_kind(lines, W, H) in OVER:
            say("given up; the bot starts a new run")
            return True
        if time.time() > end:
            still = only(lines, YES) is not None or screen_kind(lines, W, H) == "paused"
            say("the question did not go away" if still else "given up; the end screen is one the bot does not know")
            return not still  # Yes was pressed: the run is over, whatever the screen that follows is called


def tail(path: Path, n: int) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def write_down(why: str, img, lines, W: int, H: int, root: Path = ROOT) -> Path:
    """Everything about the stuck run, in a folder of its own."""
    now = time.strftime("%Y%m%d_%H%M%S")
    out = root / "stuck_runs" / now
    out.mkdir(parents=True, exist_ok=True)
    if img is not None:
        cv2.imwrite(str(out / "screen.png"), img)
    try:
        run = json.loads((root / "data" / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        run = {}
    try:
        says = json.loads((root / "data" / "bot_says.json").read_text(encoding="utf-8")).get("lines", [])
    except (OSError, ValueError, AttributeError):
        says = []
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "folder": now, "why": why, "screen": screen_kind(lines, W, H),
           "floor": run.get("floor"), "act": run.get("act"), "hp": run.get("hp"), "gold": run.get("gold"),
           "version": run.get("version"), "last_messages": says[-5:]}
    (out / "run.json").write_text(json.dumps(run, indent=1), encoding="utf-8")
    (out / "words.txt").write_text("\n".join(f"{l.center[0] / W:.3f} {l.center[1] / H:.3f} {l.text}" for l in lines),
                                   encoding="utf-8")
    (out / "messages.txt").write_text("\n".join(says), encoding="utf-8")
    logs = root / "logs"
    (out / "tried.txt").write_text("\n".join(
        ["# keepgoing"] + tail(logs / "keepgoing.txt", 15) + ["", "# unstick"] + tail(logs / "unstuck.jsonl", 12)), encoding="utf-8")
    (out / "log.jsonl").write_text("\n".join(tail(logs / time.strftime("%Y%m%d.jsonl"), 80)), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return out


def finish(out: Path, ok: bool, root: Path = ROOT) -> None:
    """The record of how it went. A run that was given up teaches nothing about playing: no lessons are drawn from it."""
    rec = {**json.loads((out / "report.json").read_text(encoding="utf-8")), "given_up": ok}
    (out / "report.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    with (root / "stuck_runs" / "list.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    if not ok:
        return
    path, run = root / "data" / "run.json", {}
    try:
        run = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**run, "reviewed": True}), encoding="utf-8")
    except (OSError, ValueError):
        pass
    (root / "logs").mkdir(exist_ok=True)
    with (root / "logs" / time.strftime("%Y%m%d.jsonl")).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"t": rec["t"], "kind": "given_up", "why": rec["why"], "floor": rec["floor"], "folder": rec["folder"]}) + "\n")
    livelog.give_up(root, run)


def main(argv=None) -> int:
    from .bot import single_instance
    from .ocr import Ocr
    why = " ".join(sys.argv[1:] if argv is None else argv) or "started by hand"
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
        return ocr.read(img), img.shape[1], img.shape[0]

    def press(what):
        if what == "esc":
            inputs.key(win, "esc")
        else:
            inputs.click(win, what.center[0] / size[0], what.center[1] / size[1])

    img = grab(win)
    size = img.shape[1], img.shape[0]
    lines = ocr.read(img)
    out = write_down(why, img, lines, *size)
    print(f"written down in stuck_runs/{out.name}")
    if screen_kind(lines, *size) not in OVER and (no := solo.why_not(lines, read_top_bar(lines, *size))):
        print(f"not given up, it could be a co-op run: {no}")
        finish(out, False)
        return 1
    ok = False
    try:
        ok = give_up(look, press)
    except inputs.NotInFront as e:
        print(e)
    if not ok:
        cv2.imwrite(str(out / "after.png"), grab(win))
    finish(out, ok)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
