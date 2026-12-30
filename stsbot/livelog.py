"""The records for a program that follows the game live. docs/log-format.md lists them all.

They go into the same logs/YYYYMMDD.jsonl as the bot's own records (Bot.log), which stay as they are; these only come on
top, with kinds of their own: decision_start, decision_made, decision_done, enemies, card_result, damage_taken, piles,
fight_end, run_end, run_killer, run_lessons, stuck_start, stuck_end.

The rules here:
- It only looks at what the bot has read anyway. It never clicks, waits or changes anything the bot uses.
- An error in it never reaches the bot (`safe`); it is written down once, as log_error.
- What was not read is null, never 0, and what is only likely says so.
- One line, one write: a reader never sees half a record.

What it has to remember (the run, the fight, open decisions) is in data/livelog.json, so that a restart of the bot neither
ends a fight twice nor forgets to end it. Off with STSBOT_OFF=livelog.
"""

from __future__ import annotations

import functools
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from . import context as cx

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "data" / "livelog.json"
LOCK = threading.RLock()  # one line at a time, whichever thread writes it
OUT_OF_FIGHT = ("loot",)  # screens that only come once a fight is won
MOVED_ON = ("campfire", "shop", "neow", "treasure_open", "upgrade_select", "remove_select")
MENUS = ("main_menu", "mode_select", "char_select")
SAME_TRIES = 3  # the same decision this often in a row without effect: stuck
NEAR = 0.04  # an enemy moves less than this between two looks
# The numbers of the piles sit on small badges (measured on 33 pictures, 1867x1050 and 2562x1440).
PILES = {"draw": (0.0448, 0.9665), "discard": (0.9535, 0.9665), "exhaust": (0.9725, 0.7685)}
PILE_SIZE = 0.022, 0.03
CIRCLED = {c: str(i) for i, c in enumerate("⓪①②③④⑤⑥⑦⑧⑨")}


# ---------- writing
def _plain(o):
    return o.item() if hasattr(o, "item") else sorted(o) if isinstance(o, (set, frozenset)) else str(o)


def append(path: Path, rec: dict) -> None:
    """One record as one line, in one write, and on its way to the disk at once."""
    line = (json.dumps(rec, default=_plain) + os.linesep).encode("utf-8")
    with LOCK, Path(path).open("ab", buffering=0) as f:
        f.write(line)


def safe(fn):
    """Whatever goes wrong in here is no reason to stop a fight."""
    @functools.wraps(fn)
    def run(self, *a, **k):
        try:
            return fn(self, *a, **k)
        except Exception as e:  # noqa: BLE001
            self._failed(fn.__name__, e)
            return None
    return run


class Off:
    """Takes every call and does nothing: advise mode, the switch, and the tests that build half a bot."""

    def __getattr__(self, name):
        return lambda *a, **k: None


OFF = Off()


# ---------- words
TECHNICAL = re.compile(r"simulat|\bLLM\b|\bJSON\b|no answer|legal play|\bprompt\b|\bmodel\b|built-in|not read|Qwen|\brules?\b|"
                       r"\bwait\b|\bI need to\b|\blet me\b|\bactually\b", re.I)


def one_sentence(text) -> str | None:
    """The first sentence of a reason that is about the game; None if there is none."""
    text = re.sub(r"^\s*following the plan:\s*", "", " ".join(str(text or "").split()))
    for part in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text):
        part = part.strip()
        if len(part) >= 8 and " " in part and not TECHNICAL.search(part):
            part = part[0].upper() + part[1:]
            return part if part[-1] in ".!?" else part.rstrip(",;:- ") + ("..." if len(text) >= 199 and text.endswith(part[1:]) else ".")
    return None


def _join(names) -> str:
    names = list(names)
    return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else ""


# ---------- pictures
def upgraded(img, x: float, y: float) -> bool | None:
    """Whether the card whose name is at (x, y) is upgraded: the game writes such names in green, which also shows where the
    next card hides the "+". Measured on 38 names: 0.055 to 0.116 of the pixels are green, or none at all."""
    if img is None:
        return None
    H, W = img.shape[:2]
    c = img[max(0, int((y - 0.016) * H)):int((y + 0.016) * H), max(0, int((x - 0.03) * W)):int((x + 0.03) * W)]
    if not c.size:
        return None
    h, s, v = cv2.split(cv2.cvtColor(c, cv2.COLOR_BGR2HSV))
    if float(((h > 45) & (h < 70) & (s > 180) & (v > 130)).mean()) > 0.03:
        return True
    return False if float(((s < 60) & (v > 200)).mean()) > 0.03 else None


def exact_name(img, name: str, x: float, y: float) -> tuple[str, bool | None]:
    """(the name with its "+", upgraded or not; None: could not be told)."""
    if re.search(r"\+\d*$", name):
        return name, True
    up = upgraded(img, x, y)
    return (name + "+" if up else name), up


def shield_shown(img, x: float, y: float) -> bool:
    """The health bar at (x, y) has the light blue outline of block, whether its number was read or not. The outline is as long
    as the bar even at 1 HP, and is looked at right of the numbers. Measured on 31 bars: its darkest channel is 180,
    without block at most 55."""
    H, W = img.shape[:2]
    part = img[max(0, int((y - 0.009) * H)):int((y - 0.002) * H), max(0, int((x + 0.036) * W)):int((x + 0.05) * W)]
    return bool(part.size) and float(np.median(part.min(axis=2), axis=1).max()) > 110


def _badge(crop, purple: bool) -> bool:
    h, s, v = (float(np.median(p)) for p in cv2.split(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)))
    return (145 <= h <= 166 and 70 <= s <= 140 and v > 45) if purple else ((h <= 6 or h >= 175) and s > 120 and v > 90)


def pile_crops(img) -> dict | None:
    """The badges of the three piles; None in place of the exhaust pile's, which is only there once a card is in it. None
    if the others are not in plain view (another screen lies over the fight)."""
    H, W = img.shape[:2]
    w, h = PILE_SIZE
    out = {k: img[round((y - h / 2) * H):round((y + h / 2) * H), round((x - w / 2) * W):round((x + w / 2) * W)].copy()
           for k, (x, y) in PILES.items()}
    if not (_badge(out["draw"], False) and _badge(out["discard"], False)):
        return None
    if not _badge(out["exhaust"], True):
        out["exhaust"] = None
    return out


def pile_number(text: str, sure: float) -> int | None:
    t = "".join(CIRCLED.get(ch, ch) for ch in text.strip())
    return int(t) if re.fullmatch(r"\d{1,2}", t) and sure >= (0.45 if t != text.strip() or len(t) == 1 else 0.8) else None


# ---------- intents
WORDS = (("sleep", r"\bsleeping\b|\basleep\b"), ("stun", r"\bstunned\b"), ("debuff", r"\bdebuff"), ("buff", r"\bbuff\b"),
         ("defend", r"\bgain(?:s)? block\b|\bdefen[ds]|\bblock\b"), ("summon", r"\bsummon"), ("status", r"\bstatus cards?\b"),
         ("heal", r"\bheal"))
KINDS = {"SingleAttack": "attack", "MultiAttack": "attack", "DeathBlow": "attack", "Unknown": None}


def intent(e, moves: list[dict]) -> dict:
    """moves: what it may be doing now by its known order of moves (foresee.py)."""
    if e.stunned:
        return {"type": "stun", "all": ["stun"], "damage": None, "hits": None, "move": None}
    known = [tuple(dict.fromkeys(KINDS.get(i, i.lower()) for i in m.get("intents") or [])) for m in moves]
    kinds = list(known[0]) if known and len(set(known)) == 1 and None not in known[0] else []
    if not kinds and e.intent_text:
        says = e.intent_text[m.start():] if (m := re.search(r"\bintends?\b|\bsleeping\b", e.intent_text, re.I)) else ""
        kinds = [k for k, words in WORDS if re.search(words, says[:90], re.I)]
    if e.intent_attack:
        kinds = ["attack"] + [k for k in kinds if k != "attack"]
    elif e.intent_attack is False:
        kinds = [k for k in kinds if k != "attack"] or ["other"]
    else:
        kinds = [k for k in kinds if k != "attack"] if not e.intent_damage else kinds
    guessed = e.doubt.startswith("its order of moves")  # no number was read; it is only what the move usually does
    read = bool(e.intent_attack and e.intent_damage and not guessed)
    return {"type": kinds[0] if kinds else None, "all": kinds, "damage": e.intent_damage if read else None,
            "hits": e.intent_hits if read else None, "move": moves[0].get("name") if len(moves) == 1 else None}


class LiveLog:
    def __init__(self, path, state=None, file: Path | None = None, ocr=None):
        """path: a function that names the log file; state: the bot's run.Run."""
        self.path, self.run, self.file, self.ocr = path, state, file or STATE, ocr
        self.errors: set = set()
        self.pool: ThreadPoolExecutor | None = None
        self.seen_piles: tuple | None = None
        self.cards_in_fight: tuple | None = None  # (fight, cards in hand and piles together at the last sure look)
        self.low_piles: int | None = None  # that sum at a look with fewer
        self.powers = 0  # Powers played since the piles were last read: they go to no pile
        self.kind = self.kind_before = ""  # the screen now, and the last other one
        self.text = ""
        self.away = False  # someone else had the mouse since the last look
        self.last_action: str | None = None
        self.before: dict | None = None  # the fight at the last look
        self.play: dict | None = None  # the card or potion on its way
        self.ended: dict | None = None  # the turn that was ended: who was about to hurt the player
        self.hurts: dict[str, tuple] = {}  # card -> what it does at the end of a turn in hand
        self.pressed_last: str | None = None
        self.elsewhere = 0  # looks in a row at another screen than the one it was stuck on
        self.repeat: tuple | None = None  # (the last decision's question, how often in a row)
        self.mute = False
        self.asked: dict[str, tuple] = {}  # the open questions, should another answer be tried
        self.offer_written = False
        self.planner = "llm"  # who made this turn's plan
        self.started = False  # the first look: what a bot before this one left open is closed
        self.shown: str | None = None  # the enemies as last written
        self.turn: int | None = None
        self.deck_read = False  # the deck's number of cards was read at this look
        self.turn_read = True  # False: the bot goes by counting, and the screen says something else
        self.raw: dict = {}  # the numbers of this look as they were read, before the bot puts them right by counting
        self.upgrades: set[int] = set()
        try:
            s = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = {}
        s = s if isinstance(s, dict) else {}
        self.s = {"seq": 0, "run": None, "fight": None, "last_fight": None, "open": {}, "stuck": None, "at": {}, **s}
        self.s["seq"] = max(self.s["seq"], self._last_seq())
        # What was read before a restart is still the best that is known; 0 HP or gold in run.json can mean "not read yet".
        if state is not None and not self.s["at"] and state.max_hp:
            self.s["at"] = {"hp": state.hp, "max_hp": state.max_hp, "gold": state.gold or None}

    def _last_seq(self) -> int:
        """The number of the last record in the log, should data/livelog.json be gone or older."""
        try:
            files = [self.path()] if Path(self.path()).exists() else sorted(Path(self.path()).parent.glob("2*.jsonl"))[-1:]
            with files[0].open("rb") as f:
                f.seek(max(0, f.seek(0, 2) - 400_000))
                return max((int(m) for m in re.findall(rb'"seq": (\d+), "run_id"', f.read())), default=0)
        except (OSError, IndexError):
            return 0

    # ---------- the frame of every record
    def _failed(self, where: str, e: Exception) -> None:
        key = where, type(e).__name__
        if key in self.errors:
            return
        self.errors.add(key)
        try:
            self._write("log_error", where=where, error=f"{type(e).__name__}: {e}"[:200])
        except Exception:  # noqa: BLE001
            pass

    def _frame(self) -> dict:
        at, run, fight = self.s["at"], self.s["run"], self.s["fight"]
        return {"run_id": run["id"] if run else None, "fight_id": fight["id"] if fight else None,
                "act": self._act(), "floor": getattr(self.run, "floor", None) or None,
                "turn": (self.turn or None) if fight and self.turn_read else None, "hp": at.get("hp"), "max_hp": at.get("max_hp"), "gold": at.get("gold")}

    def _act(self) -> int | None:
        """The bot counts the next act only once it has read its map, but the Ancient on the way there belongs to it already."""
        act = getattr(self.run, "act", None) or None
        return act + 1 if act and (self.s["run"] or {}).get("left_act") == act else act

    def _at_ancient(self) -> None:
        if self.run and self.run.floor - self.run.act_floor >= 10:  # as in Bot.route_step
            self._need_run()["left_act"] = self.run.act

    def _write(self, kind: str, frame: dict | None = None, save: bool = True, **fields) -> None:
        with LOCK:
            now = time.time()
            self.s["seq"] += 1
            append(self.path(), {"kind": kind, "t": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "time_ms": int(now * 1000),
                                 "seq": self.s["seq"], **(frame or self._frame()), **fields})
            if save:
                self._save()

    def _save(self) -> None:
        try:
            self.file.parent.mkdir(exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.s, default=_plain), encoding="utf-8")
            tmp.replace(self.file)
        except OSError:
            pass  # the records matter more than what is remembered between two starts

    # ---------- runs
    def _begin_run(self) -> None:
        base = time.strftime("%Y%m%d-%H%M%S")
        old = (self.s["run"] or {}).get("id") or ""
        self.s.update(run={"id": base if base != old else base + "b", "ended": False, "fights": 0, "decisions": 0}, fight=None,
                      last_fight=None, open={}, stuck=None)
        self.before = self.play = self.ended = self.repeat = self.shown = self.turn = None

    def _need_run(self) -> dict:
        if not self.s["run"]:
            self._begin_run()
        return self.s["run"]

    @safe
    def new_run(self) -> None:
        """A run begins. One that was never seen to end (someone closed it) ends here, with the result unknown."""
        run = self.s["run"]
        if run and not run["ended"]:
            self._end_run("unknown", None)
        self._begin_run()
        self.s["at"] = {}  # the last run's HP and gold are not this one's
        self._save()

    def _end_run(self, result: str, killed_by: dict | None, floor=None, **more) -> None:
        run = self._need_run()
        if run["ended"]:
            return
        self._close_all("The run ended." if result != "abandoned" else "The run was given up.")
        self._end_fight(result, "the run ended")
        if self.s["stuck"]:
            self._stuck_over(False, "the run ended")
        run["ended"] = True
        run["killer"] = (killed_by or {}).get("name") if (killed_by or {}).get("sure") else None
        self._write("run_end", result=result, killed_by=killed_by, last_enemies=(self.s["last_fight"] or {}).get("names", []), **more)

    @safe
    def unseen_end(self) -> None:
        """A new run is about to begin: the last one is over, if its end was never seen."""
        if self.s["run"] and not self.s["run"]["ended"]:
            self._end_run("unknown", None)

    @safe
    def lessons(self, r: dict | None) -> None:
        """What the model learned from the run (review.py). None: it gave no answer. Rules: the lists it will follow from now
        on, the general one (build null) and that of the run's build."""
        run = self.s["run"]
        if not run or run.get("taught"):
            return
        run["taught"] = True
        if r is None:
            r = dict.fromkeys(("won", "build", "summary", "mistakes", "what_worked", "lessons", "corrections", "rules"))
            self._write("run_lessons", ok=False, **r)
        else:
            self._write("run_lessons", ok=True, **r)

    def _game_over(self) -> None:
        run = self._need_run()
        killer = self._killer_named()
        if run["ended"]:
            if killer and not run.get("killer") and run.get("lost"):
                run["killer"] = killer
                self._write("run_killer", name=killer, text=self._epitaph())
            return
        at, fight = self.s["at"], self.s["fight"]
        if re.search(r"\bvictory\b", self.text, re.I):
            result = "won"
        elif self.kind_before == "paused" and not self.away:
            result = "abandoned"  # from the pause menu only "Give Up" leads here, and its end screen looks like a death
        elif self.away or at.get("hp"):
            result = "unknown"  # not seen how it came to this
        else:
            result = "lost"
        blame = None
        if result == "lost":
            blame = {"name": None, "kind": None, "sure": False, "possible": []}
            if fight and self.before:
                play, self.play = self.play, None
                lost = self._hurt(self.before["hp"], card=play, at_least=True)
                named = [x for x in lost if x["name"]]
                blame["possible"] = [x["name"] for x in named]
                if len(lost) == len(named) == 1:
                    blame.update(name=named[0]["name"], kind=named[0]["kind"], sure=True)
            if killer:
                blame.update(name=killer, kind="enemy", sure=True)
        if result == "lost" and (d := self.s["open"].get("card_play:")) and d["pick"] == "end turn":
            self._done("card_play:", True, "The turn ended.")
        run["lost"] = result == "lost"
        self._end_run(result, blame, text=self._epitaph())

    def _epitaph(self) -> str | None:
        m = re.search("[\"\u201c](.{10,})", self.text)
        return m.group(1).split("  ")[0].strip(" \"\u201d")[:200] if m else None

    def _killer_named(self) -> str | None:
        """The end screen's second page tells who it was ("The Waterfall Giant cleansed the Underdocks of The Ironclad")."""
        said = re.sub(r"[^a-z]", "", (self._epitaph() or "").lower())
        if not said or not cx.available():
            return None
        found = [n for n in cx.monster_names() if len(k := re.sub(r"[^a-z]", "", n.lower())) > 4 and k in said]
        return max(found, key=len) if found else None

    # ---------- every look at the screen
    @safe
    def look(self, kind: str, bar, lines, H: int) -> None:
        """One look: the kind of screen and its top bar, after run.Run has thrown out misread floors."""
        if not self.started:
            self.started = True
            self._close_all("The bot was restarted.", None)
        if kind != self.kind:
            self.kind_before, self.kind = self.kind, kind
        self.text = " ".join(l.text for l in lines if l.center[1] / H > 0.07)
        if kind == "paused" or kind in MENUS:
            if kind in MENUS and self.s["open"]:
                self._close_all("The game went back to the main menu.", None)
            return
        at = self.s["at"]
        for k in ("hp", "max_hp", "gold"):
            if getattr(bar, k) is not None:
                at[k] = getattr(bar, k)
        if kind == "game_over":
            self._game_over()
            self.away = False
            return
        self.deck_read = bar.deck_count is not None
        if self.deck_read:
            at["deck"] = bar.deck_count
        fight = self.s["fight"]
        if fight and kind not in ("combat", "enemy_turn", "unknown"):
            floor = self._frame()["floor"]
            if kind in OUT_OF_FIGHT:
                self._end_fight("won", "the rewards are on screen")
            elif kind == "proceed" and (floor or 0) >= 48 and at.get("hp"):
                self._end_fight("won", "the last boss is beaten")  # no rewards come after it
            elif kind in MOVED_ON or floor and fight["floor"] and floor > fight["floor"]:
                self._end_fight("unknown" if fight.get("stuck") or self.away else "won", "the run went on without a look at the rewards")
        self._settle(kind)
        self._unstuck(kind)
        self.away = False

    @safe
    def interrupted(self, why: str) -> None:
        """Someone took the mouse: what they do is not the bot's doing, and what the bot had begun may or may not have worked."""
        self.away = True
        self._close_all(f"Interrupted: {why}.", None)
        self.before = self.play = self.ended = None

    @safe
    def did(self, what: str) -> None:
        """An action that is no decision, for the stuck record."""
        self.last_action = what

    # ---------- decisions
    def _start(self, type_: str, step: str | None, options: list[dict], sig, where=(), **more) -> None:
        """A question is open. The same one again, right after the last, is a try that had no effect: no new record."""
        run = self._need_run()
        key = f"{type_}:{step or ''}"
        self.asked[key] = type_, step, options, sig, where, more
        sig = json.dumps([key, sig], default=_plain)
        n = self.repeat[1] + 1 if self.repeat and self.repeat[0] == sig else 1
        self.repeat = sig, n
        d = self.s["open"].get(key)
        if d and d["sig"] == sig:
            d["tries"] = n
        self.mute = bool(d and d["sig"] == sig) or n > (10 if type_ == "card_play" else SAME_TRIES)
        if self.mute and self.s["stuck"]:
            self.s["stuck"]["tries"] += 1
        if n == SAME_TRIES:
            self._stuck(f"the same {type_.replace('_', ' ')} decision {n} times without effect")
        if self.mute:
            return
        if d:
            self._done(key, *self._left(d))
        run["decisions"] += 1
        self.s["open"][key] = {"id": f"{run['id']}-d{run['decisions']:04d}", "type": type_, "step": step, "sig": sig, "pick": None,
                               "where": list(where), "tries": 1, "floor": self._frame()["floor"], "at": dict(self.s["at"]), "turn": self._frame()["turn"]}
        options = [{"n": i, **o} for i, o in enumerate(options, 1)]
        self._write("decision_start", decision_id=self.s["open"][key]["id"], type=type_, step=step, options=options, **more)

    def _made(self, type_: str, step: str | None, pick, reason, source: str | None, fallback: str, **more) -> None:
        key = f"{type_}:{step or ''}"
        d = self.s["open"].get(key)
        if d is None or d["pick"] == pick and pick is not None:
            return
        if d["pick"] is not None:  # it did not work, and now something else is tried: a decision of its own
            self._done(key, False, f"{self._named(d['pick'])} had no effect.")
            self.repeat = None
            t, s, options, sig, where, extra = self.asked[key]
            self._start(t, s, options, sig, where, **extra)
            d = self.s["open"][key]
        d["pick"] = pick
        if source == "llm plan":
            source = self.planner  # a later card of a plan; also the simulator's plans are called that
        elif type_ == "card_play":
            self.planner = source
        self.last_action = {"card_play": "played ", "map": "went to ", "shop": "bought "}.get(type_, "chose ") + self._named(pick)
        if pick == "end turn":
            self.last_action = "ended the turn"
        self._write("decision_made", decision_id=d["id"], type=type_, step=step, pick=pick, **more,
                    reason=one_sentence(reason) or fallback, source=source or "rules")

    @staticmethod
    def _named(pick) -> str:
        return (_join(pick) or "nothing") if isinstance(pick, list) else str(pick)

    def _done(self, key: str, ok: bool | None, happened: str, **more) -> None:
        d = self.s["open"].pop(key, None)
        if d is None:
            return
        now, was = self.s["at"], d["at"]
        changes = {k: [was[k], now[k]] for k in ("hp", "max_hp", "gold", "deck") if None not in (was.get(k), now.get(k)) and was[k] != now[k]}
        if ok:
            self.repeat = None
        self._write("decision_done", decision_id=d["id"], type=d["type"], step=d["step"], ok=ok, pick=d["pick"], happened=happened,
                    changes=changes, tries=d["tries"], **more)

    def _close_all(self, why: str, ok: bool | None = None) -> None:
        for key in list(self.s["open"]):
            self._done(key, ok, why)

    def _left(self, d: dict) -> tuple[bool | None, str]:
        """The screen of this decision is gone: what became of it."""
        pick, now, was = d["pick"], self.s["at"], d["at"]
        if pick is None:
            return False, "The bot left without choosing."
        gained = {k: now[k] - was[k] for k in ("hp", "gold", "deck") if None not in (now.get(k), was.get(k))}
        t, name = d["type"], self._named(pick)
        if t == "card_play":
            return (False, "The turn did not end.") if pick == "end turn" else (None, f"What {name} did was not seen.")
        if d["step"] == "upgrade":
            return True, f"{name} was upgraded."
        if t == "card_reward":
            if pick == "skip":
                return True, "The cards were left behind."
            if not gained.get("deck") and d.get("reads", 0) <= 3:
                return None, f"{name} was chosen; the number of cards in the deck was not read again."
            if gained.get("deck") == 0:
                return False, f"{name} did not come into the deck, which still has {now['deck']} cards."
            return True, f"{name} was taken" + (f"; the deck now has {now['deck']} cards.")
        if t == "campfire":
            if pick == "rest":
                return True, f"Rested: {gained['hp']} HP healed." if gained.get("hp", 0) > 0 else "Rested."
            return True, "The list of cards to upgrade opened." if pick == "smith" else f"Chose {name}."
        if t == "map":
            return True, f"Entered the room: {name}."
        words = [f"{abs(v)} {k.upper() if k == 'hp' else k} {'gained' if v > 0 else 'lost'}" for k, v in gained.items() if v and k != "deck"]
        words += [f"the deck now has {now['deck']} cards"] if gained.get("deck") else []
        return True, f"{'Took' if t == 'relic' else 'Chose'} {name}" + (f": {', '.join(words)}." if words else ".")

    @safe
    def deck(self, count: int | None) -> None:
        """The number of cards, read enlarged on the map after look(): the next look tells whether a card came."""
        if count is not None:
            self.s["at"]["deck"] = count

    def _settle(self, kind: str) -> None:
        """Decisions whose screen is gone are done."""
        floor = self._frame()["floor"]
        for key, d in list(self.s["open"].items()):
            if d["type"] in ("card_play", "shop") or kind in d["where"] and not (key == "map:room" and floor != d["floor"]):
                if key == "card_play:" and kind == "enemy_turn" and d["pick"] == "end turn":
                    self._done(key, True, "The turn ended.")
                continue
            if key == "map:route" or key == "map:room" and kind == "unknown" and floor == d["floor"]:
                continue  # a map that fades out is no room yet
            if d["type"] == "card_reward" and d["pick"] not in (None, "skip") and self.s["at"].get("deck") == d["at"].get("deck"):
                d["looks"], d["reads"] = d.get("looks", 0) + 1, d.get("reads", 0) + self.deck_read
                if d["reads"] <= 3 and d["looks"] <= 10:
                    continue  # the card may still be on its way to the deck, or the number was not read again yet
            ok, happened = self._left(d)
            self._done(key, ok, happened)
            if key == "map:room" and ok and (r := self.s["open"].get("map:route")) and r["pick"] is not None:
                self._done("map:route", True, "The first room of the route was entered.")

    # ---------- what is chosen where
    def _cards(self, img, cards) -> list[dict]:
        out = []
        for o in cards:
            name, up = exact_name(img, o.name, o.x, o.y)
            out.append({"name": name, "upgraded": up, "card_type": getattr(o, "kind", "") or None, "cost": getattr(o, "cost", None),
                        "text": o.text or None})
        return out

    @safe
    def reward(self, img, offers, can_skip: bool) -> None:
        self.offered = self._cards(img, offers)
        skip = [{"name": "skip", "upgraded": None, "card_type": None, "cost": None, "text": "Take none of these cards."}] if can_skip else []
        self._start("card_reward", None, self.offered + skip, [o.name for o in offers], ("card_choice", "campfire"))

    @safe
    def reward_made(self, pick: int | None, reason, source: str, why=()) -> None:
        name = "skip" if pick is None else self.offered[pick]["name"]
        self._made("card_reward", None, name, reason, source, "None of these cards makes the deck better." if pick is None
                   else f"{name} fits this deck best of the cards offered.")

    @safe
    def relic(self, relics, place: str, where, whole: bool = False) -> None:
        """relics: (name, text). whole: all that is offered, also what the bot leaves out before it chooses."""
        written, self.offer_written = self.offer_written, whole
        if "Ancient" in place:
            self._at_ancient()
        if written and not whole:
            return
        options = [{"name": n or None, "text": max(t.split(" | "), key=len).strip() or None} for n, t in relics]
        self._start("relic", None, options, [place, [n for n, _ in relics]], where, place=place)

    @safe
    def relic_made(self, name: str, reason, source: str) -> None:
        self._made("relic", None, name, reason, source, f"{name} helps this deck most of what is offered.")

    @safe
    def event(self, title: str, story: str, options) -> None:
        self._start("event", None, [{"name": o.title, "text": o.text or None} for o in options],
                    [title, [(o.title, o.text) for o in options]], ("unknown", "reward"), title=title, story=story or None)

    @safe
    def event_made(self, name: str, reason, source: str, only: bool) -> None:
        self._made("event", None, name, reason, source, "It is the only way on." if only else f"{name} costs the least for what it gives.")

    @safe
    def campfire(self, options, lines, W: int, H: int) -> None:
        """What an option does stands under its name, where the game shows it."""
        out = []
        for name, (x, y) in sorted(options.items(), key=lambda kv: kv[1][0]):
            under = sorted((l for l in lines if abs(l.center[0] / W - x) < 0.07 and 0.11 < l.center[1] / H - y < 0.24), key=lambda l: l.center[1])
            out.append({"name": name, "text": " ".join(l.text for l in under) or None})
        self._start("campfire", None, out, sorted(options), ("campfire",))

    @safe
    def campfire_made(self, pick: str, hp: int, max_hp: int) -> None:
        self._made("campfire", None, pick, None, "rules", f"HP is low at {hp} of {max_hp}, so it rests." if pick == "rest"
                   else f"HP is fine at {hp} of {max_hp}, so a card gets better instead.")

    @safe
    def upgrade(self, img, pages) -> None:
        cards, seen = [], set()
        for c in (c for page, _ in pages for c in page if c.name != "Unknown card"):
            if (c.name, c.text) not in seen:
                seen.add((c.name, c.text))
                # The picture is the last page's only, so the "+" has to come from the name here.
                cards.append({"name": c.name, "upgraded": "+" in c.name or None, "card_type": c.kind or None, "cost": None, "text": c.text or None})
        self.at_fire = self.kind_before == "campfire" or bool((d := self.s["open"].get("campfire:")) and d["pick"] == "smith")
        self._start("campfire" if self.at_fire else "event", "upgrade", cards, sorted(n for n, _ in seen), ("upgrade_select",))

    @safe
    def upgrade_made(self, name: str, source: str) -> None:
        self._made("campfire" if self.at_fire else "event", "upgrade", name, None, source, f"{name} gains the most from an upgrade.")

    @safe
    def shop(self, wares, gold: int, img) -> None:
        out = []
        for w in wares:
            name, up = exact_name(img, w.name, w.x, w.y - 0.103) if w.kind == "card" and w.name else (w.name, None)
            text = "Remove a card from the deck." if w.kind == "removal" else w.text
            out.append({"name": "card removal" if w.kind == "removal" else name or None, "ware": w.kind, "upgraded": up,
                        "card_type": w.card_kind or None, "text": text or None, "price": w.price, "affordable": w.price <= gold})
        self.bought_here = []
        self._start("shop", None, out, [gold, [(w.kind, w.slot, w.price) for w in wares]])

    @safe
    def shop_made(self, buys, reason: str) -> None:
        source, _, why = reason.partition(": ")
        names = [b.name + (f" ({b.target})" if b.target else "") for b in buys]
        self._made("shop", None, names, why, source, f"{_join(names)} help{'s' if len(names) == 1 else ''} the deck most for the gold." if names
                   else "Nothing here is worth the gold.")

    @safe
    def bought(self, name: str, paid: int, left: int) -> None:
        self.bought_here.append({"name": name, "paid": paid})
        self.s["at"]["gold"] = left

    @safe
    def shop_done(self) -> None:
        if (d := self.s["open"].get("shop:")) is None:
            return
        got, want = self.bought_here, len(d["pick"] or [])
        self._done("shop:", len(got) == want, (f"Bought {_join(b['name'] for b in got)} for {sum(b['paid'] for b in got)} gold." if got else
                                               "Bought nothing.") + ("" if len(got) == want else f" {want - len(got)} of the {want} planned did not work."),
                   bought=got)

    @safe
    def route(self, routes, why: str) -> None:
        self._start("map", "route", [{"name": f"route {i}", "text": " ".join(r.summary().split())} for i, r in enumerate(routes, 1)],
                    [self._frame()["floor"], [r.summary() for r in routes]], why=why)

    @safe
    def route_made(self, n: int, reason, source: str) -> None:
        self._made("map", "route", f"route {n}", reason, source, "It is the best way up for the deck and the HP left.")

    @safe
    def room(self, rooms, pick, reason=None, fallback: str = "It is the next room of the planned route.") -> None:
        """A room is about to be clicked. rooms: those of the map as read (their kind, whether they can be entered); pick: one
        of them, or the name of what is no such room (the boss, an Ancient)."""
        floor = self._frame()["floor"]
        open_ = sorted((r for r in rooms if r.reachable), key=lambda r: r.x)
        kinds = [r.kind for r in open_]
        name = pick if isinstance(pick, str) else pick.kind
        if name == "ancient":
            self._at_ancient()
        n = next((i for i, r in enumerate(open_, 1) if r is pick), None)
        if n is None:
            kinds.append(name)
            n = len(kinds)
        self._start("map", "room", [{"name": k, "text": None} for k in kinds], [floor, name], ("map",))
        self._made("map", "room", name, reason, "rules", fallback, pick_n=n)

    # ---------- fights
    def _need_fight(self, c) -> dict:
        run, f, floor = self._need_run(), self.s["fight"], self._frame()["floor"]
        if run["ended"]:  # a run that someone began by hand
            self._begin_run()
            run, f = self.s["run"], None
        hps = {e.max_hp for e in c.enemies}
        if f:
            shared = not hps or bool(hps & {e["max_hp"] for e in f["enemies"]})
            if floor and f["floor"] and floor > f["floor"] and not shared or c.turn < f["turns"] and not shared:
                self._end_fight("unknown" if f.get("stuck") or self.away else "won", "another fight began")
                f = None
            elif c.turn == 1 and f["turns"] > 2 and c.hp == f["hp_start"]:  # the saved game was loaded: the same fight again
                f.update(hp_lost=0, enemies=[])
                self.before = None
        elif (last := self.s["last_fight"]) and last["floor"] == floor and hps & set(last["max_hps"]) and c.turn >= last["turns"] and time.time() - last["t"] < 30:
            return None  # the last picture of a fight that has ended
        if f is None:
            run["fights"] += 1
            f = self.s["fight"] = {"id": f"{run['id']}-f{run['fights']:02d}", "floor": floor, "hp_start": c.hp, "hp_lost": 0, "turns": c.turn or 0,
                                   "enemies": [], "count": 0, "max_hps": [], "t": time.time()}
            self.before = self.play = self.ended = self.shown = None
        f["turns"] = max(f["turns"], c.turn or 0) if (c.turn or 0) - f["turns"] < 5 else f["turns"]
        f["max_hps"] = sorted(set(f["max_hps"]) | hps)
        return f

    def _match(self, f: dict, enemies) -> list[dict | None]:
        """The enemy of the fight that each one read is. None: read twice."""
        known, out, taken = f["enemies"], [None] * len(enemies), set()
        doubles = {j for j, e in enumerate(enemies) for o in enemies[:j] if abs(o.x - e.x) < 0.02 and abs(o.y - e.y) < 0.02}

        def free(k):
            return k["id"] not in taken and (k["alive"] or k["alive"] is None or k.get("returns"))
        for fits in (lambda k, e: k["max_hp"] == e.max_hp and abs(k["x"] - e.x) < NEAR,
                     lambda k, e: k["max_hp"] == e.max_hp,
                     lambda k, e: abs(k["x"] - e.x) < NEAR):  # its max HP was misread, or it stood up with more
            for j, e in enumerate(enemies):
                if out[j] is None and j not in doubles:
                    best = min((k for k in known if free(k) and fits(k, e)), key=lambda k: abs(k["x"] - e.x), default=None)
                    if best:
                        out[j] = best
                        taken.add(best["id"])
        for j, e in enumerate(enemies):
            if out[j] is None and j not in doubles:
                f["count"] += 1
                out[j] = {"id": f"e{f['count']}", "name": None, "alive": True, "missed": 0}
                known.append(out[j])
        return out

    @safe
    def as_read(self, c, icons: bool = False) -> None:
        """The numbers as the screen shows them. The bot then puts some right by counting (turnwatch.py), which is good to play
        by but is no reading: where the two differ, the log says null. icons: the statuses have been read by now too."""
        if not icons:
            self.raw = {"of": c, "turn": c.turn, "block": c.block}
        elif self.raw.get("of") is c:
            self.raw.update(player=dict(c.statuses), foes=[(e, e.block, dict(e.statuses)) for e in c.enemies])

    def _raw(self, c) -> dict:
        return self.raw if self.raw.get("of") is c else {}

    @safe
    def fight(self, c, img) -> None:
        """The first thing at each look at a fight: what the last card or the enemies' turn did."""
        f = self._need_fight(c)
        if f is None:
            return
        self.turn = c.turn or None
        raw = self._raw(c)
        self.turn_read = raw.get("turn", c.turn) == c.turn
        self.s["at"].update(hp=c.hp, max_hp=c.max_hp)
        who = self._match(f, c.enemies)
        for k, e in zip(who, c.enemies):
            if k:
                block = e.block if e.block or not shield_shown(img, e.x, e.y) else None
                k.update(x=float(e.x), max_hp=e.max_hp, hp=e.hp, block=block, alive=e.hp > 0, missed=0)
        for k in f["enemies"]:
            if k not in who and k["alive"] is not False:
                k["missed"] += 1
                k["alive"] = False if k["missed"] > 1 else None  # one look can miss an enemy
        block = c.block if c.block or not shield_shown(img, c.player_x, c.player_y) else None
        block = block if raw.get("block", c.block) == c.block else None
        now = {"hp": c.hp, "block": block, "energy": c.energy, "turn": c.turn, "hand": sorted(h.name for h in c.hand),
               "foes": {k["id"]: {"hp": k["hp"], "block": k["block"]} for k in who if k and k["alive"]}}
        was, self.before = self.before, now
        if was:
            if self.play:
                self._finish_play(now, was)
            elif self.ended and c.turn != was["turn"]:
                if (d := self.s["open"].get("card_play:")) and d["pick"] == "end turn":
                    self._done("card_play:", True, "The turn ended.")
                if was["hp"] > c.hp:
                    self._hurt(was["hp"] - c.hp)
            elif was["hp"] > c.hp:
                self._hurt(was["hp"] - c.hp)
        if c.turn != (was or now)["turn"]:
            self.ended = None
        if (st := self.s["stuck"]) and st.get("key") is not None and st["key"] != self._key(now):
            self._stuck_over(True, None)
        if st and self.s["stuck"]:
            st["key"] = st.get("key") or self._key(now)

    @staticmethod
    def _key(now: dict) -> str:
        """What changes when a fight gets on. Not block: its number is sometimes missed."""
        return json.dumps([now["hp"], now["energy"], now["turn"], now["hand"], {k: v["hp"] for k, v in now["foes"].items()}])

    def _estimate(self, foe: dict) -> int:
        """The damage the card shows, for an enemy that has vanished: did it take that much?"""
        p = self.play
        if not (p["all"] or p["target"] == foe["id"] or len(self.before_foes) == 1):
            return 0
        return int(p["damage"] * (1.5 if foe["id"] in p["vulnerable"] else 1)) * p["hits"]

    def _finish_play(self, now: dict | None, was: dict | None = None) -> None:
        """The card or potion on its way has landed. now: the fight after it; None: the fight is over."""
        p, self.play = self.play, None
        was = was or self.before
        if not p or not was:
            return
        self.play, self.before_foes = p, was["foes"]
        f = self.s["fight"] or self.s["last_fight"]
        names = {k["id"]: k for k in f["enemies"]}
        foes, died, unseen = [], [], []
        for i, b in was["foes"].items():
            a, k = (now["foes"].get(i) if now else None), names[i]
            if a:
                hp = b["hp"] - a["hp"]
                wall = b["block"] - a["block"] if None not in (a["block"], b["block"]) else None
                wall = None if wall is None else max(0, wall)
                foes.append({"id": i, "name": k["name"], "damage": None if hp < 0 or wall is None else hp + wall, "hp_lost": max(0, hp),
                             "block_lost": wall, "hp": a["hp"], "block": a["block"], "died": a["hp"] <= 0})
            else:
                aimed = p["all"] or p["target"] == i or len(was["foes"]) == 1
                dead = (now is None and aimed) or k["alive"] is False or self._estimate({"id": i}) >= b["hp"] + (b["block"] or 0) > 0
                if dead:
                    k["alive"] = False
                foes.append({"id": i, "name": k["name"], "damage": b["hp"] + b["block"] if dead and b["block"] is not None else None,
                             "hp_lost": b["hp"] if dead else None, "block_lost": b["block"] if dead else None, "hp": 0 if dead else None,
                             "block": 0 if dead else None, "died": True if dead else None})
                if not dead:
                    unseen.append(i)
            if foes[-1]["died"]:
                died.append({"id": i, "name": k["name"]})
        self.play = None
        self.powers += p["power"]
        others = self._others(p, foes)
        hp = now["hp"] if now else self.s["at"].get("hp")
        lost = max(0, was["hp"] - hp) if hp is not None else None
        gained = now["block"] - was["block"] if now and None not in (now["block"], was["block"]) else None
        same = now and (now["energy"], now["hand"], now["hp"], now["foes"], now["block"]) == (was["energy"], was["hand"], was["hp"], was["foes"], was["block"])
        d = self.s["open"].get("card_play:")
        id_ = d["id"] if d else p["decision_id"]
        if same and not p["potion"]:  # a potion has left the belt by now, and may give only a status. Else: the click looked as if it had worked
            self._done("card_play:", False, f"{p['name']} was not played: nothing changed.")
            return
        by = " by other effects it set off" if others else ""
        hits = [f"{x['damage']} damage to {x['name'] or 'the enemy'}{by}" for x in foes if x["damage"]]
        hits += [f"at least {x['hp_lost']} damage to {x['name'] or 'the enemy'}" for x in foes if x["damage"] is None and x["hp_lost"]]
        hits += [f"{x['name'] or 'an enemy'} died" for x in foes if x["died"]]
        hits += [f"{gained} block gained"] if gained and gained > 0 else []
        hits += [f"{lost} HP lost"] if lost else []
        self._done("card_play:", True, f"{p['name']} was {'used' if p['potion'] else 'played'}" + (f": {', '.join(hits)}." if hits else "."))
        self._write("card_result", decision_id=id_, card=None if p["potion"] else p["name"], upgraded=p["upgraded"],
                    potion=p["name"] if p["potion"] else None, target_id=p["target"], enemies=foes, other_effects=others, died=died, not_seen=unseen,
                    block_gained=gained if gained is None or gained >= 0 else None, hp_lost=lost)
        if lost:
            self._hurt(lost, card=p)

    @staticmethod
    def _others(p: dict, foes: list[dict]) -> bool | None:
        """Whether the damage came from something else than the card (Hellraiser plays a Strike that it drew). None: more than
        its text says, which other effects or the card's own rules can explain."""
        dealt = [(x["id"], x["damage"]) for x in foes if x["damage"]]
        if not dealt:
            return False
        if p["harmless"]:
            return True
        fits = all((p["all"] or i == p["target"]) and n <= int(p["damage"] * (1.5 if i in p["vulnerable"] else 1)) * p["hits"] for i, n in dealt)
        return False if fits else None

    def _hurt(self, lost: int, card: dict | None = None, at_least: bool = False) -> list[dict]:
        """HP was lost: who did it, as far as that adds up. Returns those that may have."""
        f = self.s["fight"]
        f["hp_lost"] += lost
        during, sources, sure = "own turn", [], False
        if card:
            during = f"{'potion' if card['potion'] else 'card'} {card['name']}"
            if card["self_loss"]:
                sources = [{"kind": "potion" if card["potion"] else "card", "id": None, "name": card["name"], "damage": card["self_loss"]}]
                sure = lost == card["self_loss"]
        elif self.ended:
            during, e = "enemy turn", self.ended
            hits = e["blockable"]
            total = max(0, sum(x["damage"] for x in hits) - (e["block"] or 0)) + sum(x["damage"] for x in e["loss"])
            sources = [dict(x) for x in hits + e["loss"]]
            sure = e["block"] is not None and e["whole"] and (total >= lost if at_least else total == lost)
            if sure and e["block"] and len(hits) > 1:  # who ran into the block first is not to be seen
                sources = [{**x, "damage": x["damage"] if x in e["loss"] else None} for x in sources]
            elif sure and e["block"] and hits:
                sources[0]["damage"] = max(0, hits[0]["damage"] - e["block"])
        if not sure:
            sources = [{**x, "damage": None} for x in sources]
        self._write("damage_taken", amount=lost, at_least=at_least, during=during, sure=sure, sources=sources)
        return sources

    @safe
    def details(self, c, img, names, room: str, foresight) -> None:
        """The fight once names, statuses and intents have been read."""
        f = self.s["fight"]
        if not f:
            return
        out = []
        raw = self._raw(c)
        foes = {id(e): (block, on) for e, block, on in raw.get("foes", [])}
        self.ids = self._match(f, c.enemies)
        for i, (k, e) in enumerate(zip(self.ids, c.enemies)):
            if not k:
                continue
            name = re.sub(r"^[\W\d]+", "", names[i]) if i < len(names) and names[i] else ""  # "15Frog Knight": the number of an icon beside it
            k["name"] = name or k["name"]
            k["returns"] = any(p in e.statuses for p in ("Reattach", "Adaptable", "Illusion"))
            m = cx.monster(k["name"]) if k["name"] and cx.available() else None
            moves = [x for x in (m or {}).get("moves") or [] if x.get("id") in foresight.states(i)] if m and e.hp > 0 else []
            k["intent"] = intent(e, moves)
            block, on = foes.get(id(e), (e.block, e.statuses))
            k["block"] = None if block != e.block else e.block or k.get("block")  # null stays null
            k["vulnerable"] = bool(e.statuses.get("Vulnerable"))
            if e.hp > 0:
                out.append({"id": k["id"], "name": k["name"], "hp": e.hp, "max_hp": e.max_hp, "block": k["block"],
                            "statuses": self._statuses(e.statuses, on) + self._unseen(k, on, e.statuses, c.turn), "intent": k["intent"]})
        f["names"] = [k["name"] for k in f["enemies"] if k["name"]]
        self.hurts = {h.name: (h.effects.end_hurt, h.effects.end_loss + h.effects.loss_per_card * len(c.hand)) for h in c.hand if h.effects}
        gone = [{"id": k["id"], "name": k["name"], "died": True if k["alive"] is False else None} for k in f["enemies"] if not k["alive"]]
        player = {"block": (self.before or {}).get("block"), "energy": c.energy, "statuses": self._statuses(c.statuses, raw.get("player", c.statuses))}
        shown = json.dumps([c.turn, out, gone, player])
        if shown != self.shown:
            self.shown = shown
            self._write("enemies", fight_type=room, enemies=out, gone=gone, player=player)

    @staticmethod
    def _unseen(k: dict, statuses: dict, listed: dict, turn: int) -> list[dict]:
        """Statuses that this enemy had a moment ago and that no longer show: they count down by one, so one of 2 or more
        that is gone at once was most likely not read. Null for this turn and the next, then it is taken for gone."""
        had = k.setdefault("had", {})
        had.update({n: [v, turn] for n, v in statuses.items() if n != "?" and v})
        return [{"name": n, "amount": None} for n, (v, t) in had.items() if not statuses.get(n) and not listed.get(n) and v > 1 and 0 <= turn - t <= 1]

    @staticmethod
    def _statuses(statuses: dict, read: dict) -> list[dict]:
        return [{"name": None if n == "?" else n, "amount": v if read.get(n) == v else None} for n, v in statuses.items() if v]

    @safe
    def piles(self, img, hand: int) -> None:
        """How many cards are in the piles. Read beside the bot, while it waits for the model or the mouse."""
        ocr = self.ocr
        crops = pile_crops(img) if getattr(ocr, "device", "") == "onnx" and getattr(ocr, "_ocr", None) is not None else None
        key = (crops and tuple(None if v is None else v.tobytes() for v in crops.values())), hand
        if crops is None or key == self.seen_piles:
            return
        self.seen_piles = key
        self.pool = self.pool or ThreadPoolExecutor(1, thread_name_prefix="piles")
        powers, self.powers = self.powers, 0
        self.pool.submit(self._read_piles, ocr, crops, hand, self._frame(), powers)

    @safe
    def _read_piles(self, ocr, crops: dict, hand: int, frame: dict, powers: int = 0) -> None:
        there = [k for k, v in crops.items() if v is not None]
        found = {k: pile_number(*r) for k, r in zip(there, ocr._recognize_new([crops[k] for k in there]))}
        # No badge at the exhaust pile's place, with the other two in plain view: no card is in it.
        n = [found.get("draw"), found.get("discard"), found.get("exhaust") if crops["exhaust"] is not None else 0]
        self._write("piles", frame, False, draw=n[0], discard=n[1], exhaust=n[2], hand=hand,
                    sure=self._all_there(n, hand, frame["fight_id"], powers))

    def _all_there(self, n: list, hand: int, fight: str | None, powers: int) -> bool:
        """Whether no card is missing against the look before: one that is still flying to its pile is in no number yet."""
        if None in n:
            return False
        total = sum(n) + hand
        last = self.cards_in_fight[1] - powers if self.cards_in_fight and self.cards_in_fight[0] == fight else 0
        if total < last and self.low_piles != total:
            self.low_piles, self.cards_in_fight = total, (fight, last)
            return False
        self.cards_in_fight, self.low_piles = (fight, total), None  # the same twice: a card is really gone
        return True

    # ---------- card plays
    @safe
    def turn_options(self, c, img, potions=(), left: bool = False) -> None:
        """What can be done now. left: nothing can be played, so the texts were not read again."""
        out = []
        self.cards = []
        for h in c.hand:
            name, up = exact_name(img, h.name, h.x, h.y)
            self.cards.append((name, up))
            e = h.effects
            cost = "X" if h.x_cost else h.cost
            can = None if e is None or h.cost is None and not h.x_cost else bool(not e.unplayable and (h.x_cost or h.cost <= c.energy))
            out.append({"name": name, "what": "card", "upgraded": up, "card_type": (e.kind if e else "") or None, "cost": cost,
                        "text": (e.text if e else "") or None, "playable": False if left else can})
        out += [{"name": p.name, "what": "potion", "text": p.text or None} for p in potions]
        out.append({"name": "end turn", "what": "end_turn", "text": None})
        foes = sorted((e.max_hp, e.hp) for e in c.enemies)
        self._start("card_play", None, out, [c.turn, c.energy, sorted(h.name for h in c.hand), foes, c.hp], energy=c.energy)

    def _foe(self, c, target: int | None) -> dict | None:
        f = self.s["fight"]
        return self._match(f, c.enemies)[target] if f and target is not None else None

    @safe
    def card_made(self, c, action, reason="", source="rules") -> None:
        if action is None:
            left = [h for h in c.hand if h.effects and not h.effects.unplayable and h.cost is not None and h.cost <= c.energy]
            self._made("card_play", None, "end turn", reason, source, f"Nothing in hand is worth playing with {c.energy} energy left." if left
                       else f"No card in hand can be played with {c.energy} energy left.", target_id=None, target=None)
            return
        h, e = c.hand[action.card], c.hand[action.card].effects
        name, up = self.cards[action.card]
        foe = self._foe(c, action.target)
        to = (foe or {}).get("name") or "the enemy"
        coming = c.coming
        if e and e.damage:
            why = f"{name} hits {'all enemies' if e.all_enemies else to} for {e.damage}" + (f" {e.hits} times." if e.hits > 1 else ".")
        elif e and e.block:
            why = f"{name} gives {e.block} block" + (f" against the {coming} damage that is coming." if coming else ".")
        elif e and e.kind == "Power":
            why = f"{name} works for the rest of the fight."
        else:
            why = f"{name} is the best play this turn."
        self._made("card_play", None, name, reason, source, why, target_id=(foe or {}).get("id"), target=(foe or {}).get("name"))
        self._going(name, up, False, e, foe, c, h.x_cost)

    @safe
    def potion_made(self, c, p, target: int | None, reason, source: str) -> None:
        foe = self._foe(c, target)
        self._made("card_play", None, p.name, reason, source, f"{p.name} helps most right now.", target_id=(foe or {}).get("id"),
                   target=(foe or {}).get("name"))
        self._going(p.name, None, True, p.effects, foe, c, False)

    def _going(self, name, up, potion: bool, e, foe, c, x_cost: bool) -> None:
        d = self.s["open"].get("card_play:")
        self.next = {"name": name, "upgraded": up, "potion": potion, "target": (foe or {}).get("id"), "decision_id": d["id"] if d else None,
                     "all": bool(e and e.all_enemies), "power": bool(e and e.kind == "Power" and not potion),
                     "harmless": bool(e and e.known and e.text and not re.search(r"\bdamage\b", e.text, re.I)), "damage": e.damage if e else 0,
                     "hits": (e.hits * e.plays * (max(1, c.energy) if x_cost else 1)) if e else 1, "self_loss": e.self_loss if e else 0,
                     "vulnerable": [k["id"] for k in self.s["fight"]["enemies"] if k.get("vulnerable")] if self.s["fight"] else []}

    @safe
    def played(self) -> None:
        """The game took it: the next look tells what it did."""
        self.play = self.next

    @safe
    def refused(self) -> None:
        d = self.s["open"].get("card_play:")
        if d:
            self._done("card_play:", False, f"The game did not take {self._named(d['pick'])}.")

    @safe
    def choice_open(self) -> None:
        """The card just played asks to choose cards: it has worked, and what it did comes with the next look at the fight."""
        if self.play and self.s["open"].get("card_play:"):
            self._done("card_play:", True, f"{self.play['name']} was {'used' if self.play['potion'] else 'played'} and asks to choose a card.")

    @safe
    def turn_ended(self, c) -> None:
        """End Turn was clicked: who is about to hurt the player, by the numbers on screen."""
        f = self.s["fight"]
        if not f or not self.before:
            return
        hits, whole = [], True
        for k, e in zip(self._match(f, c.enemies), c.enemies):
            if not k or e.hp <= 0:
                continue
            it = k.get("intent") or {}
            damage = e.incoming if e.intent_damage else (it.get("damage") or 0) * (it.get("hits") or 1)
            if damage:
                hits.append({"kind": "enemy", "id": k["id"], "name": k["name"], "damage": damage})
            whole &= bool(damage) or it.get("type") not in (None, "attack")  # else: an intent that was not read
        loss = []
        for h in c.hand:
            hurt, gone = self.hurts.get(h.name, (0, 0))
            for n, to in ((hurt, hits), (gone, loss)):
                if n:
                    to.append({"kind": "card", "id": None, "name": h.name, "damage": n})
        for name in ("Disintegration", "Constrict"):
            if n := c.statuses.get(name):
                hits.append({"kind": "effect", "id": None, "name": name, "damage": n})
        if c.gas:
            hits.append({"kind": "effect", "id": None, "name": "Gas Bomb", "damage": c.gas})
        block = c.block or self.before["block"] if self._raw(c).get("block", c.block) == c.block else None
        self.ended = {"blockable": hits, "loss": loss, "block": block, "whole": whole}

    def _end_fight(self, result: str, how: str) -> None:
        f = self.s["fight"]
        if not f:
            return
        hp = self.s["at"].get("hp")
        if result == "won" and self.before:
            if self.play:
                self._finish_play(None)
            elif hp is not None and hp < self.before["hp"]:
                self._hurt(self.before["hp"] - hp, at_least=True)  # Burning Blood may have healed some of it already
                f["healed"] = True
            if self.s["open"].get("card_play:"):
                self._done("card_play:", True, "The fight ended.")
        elif self.s["open"].get("card_play:"):
            self._done("card_play:", None, "The fight ended.")
        self._write("fight_end", result=result, how=how, turns=(f["turns"] or None) if self.turn_read else None, hp_lost=f["hp_lost"], hp_lost_at_least=bool(f.get("healed")), hp_start=f["hp_start"], hp_end=hp,
                    enemies=[{"id": k["id"], "name": k["name"]} for k in f["enemies"]], was_stuck=bool(f.get("stuck")))
        self.s["last_fight"] = {**f, "t": time.time(), "names": [k["name"] for k in f["enemies"] if k["name"]]}
        self.s["fight"] = None
        self.before = self.play = self.ended = self.shown = self.turn = self.repeat = None
        self._save()

    # ---------- stuck
    @safe
    def stuck(self, why: str) -> None:
        self._stuck(why)

    def _stuck(self, why: str) -> None:
        st = self.s["stuck"]
        if st:
            return  # the same trouble goes on: one record is enough
        self._need_run()
        tries = max([self.repeat[1] if self.repeat else 1] + [d["tries"] for d in self.s["open"].values()])
        self.pressed_last, self.elsewhere = None, 0
        self.s["stuck"] = {"kind": self.kind, "floor": self._frame()["floor"], "since": time.time(), "tries": tries, "why": why,
                           "key": self._key(self.before) if self.before and self.kind == "combat" else None}
        if self.s["fight"]:
            self.s["fight"]["stuck"] = True
        self._write("stuck_start", screen=self.kind or None, last_action=self.last_action, tries=tries, why=why,
                    likely_cause=self._cause(why), text=self.text[:300] or None)

    def _cause(self, why: str) -> str:
        asks = re.search(r"\b(?:choose|select)\s*(?:a|an|\d+|any number of)?\s*(?:\w+\s+)?cards?\b[^.]{0,60}", self.text, re.I)
        if asks:
            return f"The game waits for a choice of cards: \"{asks.group(0).strip()}\"."
        if self.kind == "unknown":
            return "The bot does not know this screen."
        if "does not end" in why or self.last_action == "ended the turn":
            return "Something lies over the fight, so the click on End Turn does not reach the button."
        if self.last_action:
            return f"The game did not react when the bot {self.last_action}."
        return "The clicks have no effect on this screen."

    @safe
    def pressed(self, what: str) -> None:
        """An attempt to get unstuck."""
        self.pressed_last = what
        if self.s["stuck"]:
            self.s["stuck"]["tries"] += 1

    def _unstuck(self, kind: str) -> None:
        st = self.s["stuck"]
        if not st:
            return
        self.elsewhere = self.elsewhere + 1 if kind not in (st["kind"], "unknown") else 0
        if self._frame()["floor"] != st["floor"] or self.elsewhere >= 2:
            self._stuck_over(True, None)

    def _stuck_over(self, recovered: bool, how: str | None) -> None:
        st, self.s["stuck"] = self.s["stuck"], None
        how = how or ("a person used the mouse" if self.away else f"pressed {self.pressed_last}" if self.pressed_last else None)
        self._write("stuck_end", recovered=recovered, how=how, screen=self.kind or None, tries=st["tries"], seconds=round(time.time() - st["since"], 1),
                    why=st["why"])
        self.repeat = None


def give_up(root: Path, run: dict) -> None:
    """The run was given up by giveup.py, with the bot stopped: its fight and the run itself end as abandoned."""
    file = Path(root) / "data" / "livelog.json"
    if not file.exists():
        return
    from types import SimpleNamespace
    state = SimpleNamespace(act=run.get("act"), floor=run.get("floor"), hp=run.get("hp") or 0, max_hp=run.get("max_hp") or 0, gold=run.get("gold"))
    log = LiveLog(lambda: Path(root) / "logs" / time.strftime("%Y%m%d.jsonl"), state, file)
    safe(LiveLog._end_run)(log, "abandoned", None)
