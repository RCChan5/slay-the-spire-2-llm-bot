"""Is this run surely a solo one? Giving up a co-op run would end it for everybody, so tools.keepgoing gives up solo runs
only (user's rule, 2026-12-22), and whatever is not certain counts as co-op.

The game shows no plain sign of it, so the bot remembers which run it began itself by clicking "Singleplayer"
(data/solo.json) and follows it from floor to floor. After every break in which someone could have opened another run (the
bot was started again, the user had the mouse, the main menu was on screen) the top bar has to show that same run.
A run begun by hand is never certain.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "solo.json"
SHORT = 180.0  # seconds: early runs all look alike, so there the break must have been this short
EARLY = 3  # floors below this
NEAR = 3  # floors: a number can be misread by one or two, or not be read for a room or two
MISSES = 5  # readings in a row that do not fit; one may be misread
REFRESH = 20.0
TEAM = re.compile(r"co-?op\b|multiplayer|teammate|disconnect|\blobby\b|\bplayers\b", re.I)


def load(path: Path = PATH) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and all(isinstance(d.get(k), (int, float)) for k in ("t", "floor")) else None
    except (OSError, ValueError):
        return None


def same(rec: dict | None, bar, now: float) -> bool:
    """The top bar shows the run of the record."""
    if not rec or None in (bar.floor, bar.hp, bar.max_hp, bar.gold):
        return False
    if (bar.floor, bar.max_hp, bar.gold) != (rec["floor"], rec.get("max_hp"), rec.get("gold")):
        return False
    return bar.floor >= EARLY or (bar.hp == rec.get("hp") and 0 <= now - rec["t"] <= SHORT)


def why_not(lines, bar, now: float | None = None, path: Path = PATH) -> str:
    """"" if the run on screen is surely a solo one, otherwise what is missing."""
    rec = load(path)
    if rec is None:
        return "the bot did not begin this run as a solo run"
    if any(TEAM.search(l.text) for l in lines):
        return "the screen speaks of other players"
    return "" if same(rec, bar, time.time() if now is None else now) else "the top bar does not show the solo run the bot began"


class Solo:
    """What the bot keeps up to date while it plays."""

    def __init__(self, path: Path = PATH):
        self.path, self.rec = path, load(path)
        self.checking: float | None = time.time()  # since when it has to be shown that this is still the run
        self.misses = 0

    def begin(self, now: float) -> None:
        self.rec, self.checking, self.misses = {"t": now, "floor": 0}, None, 0
        self._write()

    def end(self) -> None:
        self.rec = None
        self.path.unlink(missing_ok=True)

    def doubt(self, now: float) -> None:
        self.checking, self.misses = self.checking or now, 0

    def look(self, bar, now: float) -> str:
        """Returns why the run no longer counts as solo, when that happens."""
        if self.rec is None or None in (bar.floor, bar.hp, bar.max_hp, bar.gold):
            return ""
        fits = (same(self.rec, bar, self.checking) if self.checking is not None
                # Without a break no other run can have come up: only a reading that makes no sense is refused.
                else bar.floor - self.rec["floor"] in (0, 1) or abs(bar.floor - self.rec["floor"]) <= NEAR
                and (bar.max_hp == self.rec.get("max_hp") or bar.gold == self.rec.get("gold")))
        if not fits:
            self.misses += 1
            if self.misses >= MISSES:
                was = ", ".join(f"{k} {v}" for k, v in self.rec.items() if k != "t")
                self.end()
                return (f"this no longer counts as the solo run the bot began (it had {was}; now floor {bar.floor}, hp {bar.hp}, "
                        f"max_hp {bar.max_hp}, gold {bar.gold}" + (", after a break)" if self.checking is not None else ")"))
            return ""
        self.checking, self.misses = None, 0
        new = {"floor": bar.floor, "hp": bar.hp, "max_hp": bar.max_hp, "gold": bar.gold}
        if now - self.rec["t"] > REFRESH or any(self.rec.get(k) != v for k, v in new.items()):
            self.rec = {"t": now, **new}
            self._write()
        return ""

    def _write(self) -> None:
        self.path.parent.mkdir(exist_ok=True)
        self.path.write_text(json.dumps(self.rec), encoding="utf-8")
