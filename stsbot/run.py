"""What the bot knows about the current run: character, floor, deck. Saved in data/run.json.

The deck starts as the character's starter deck and grows with every card the bot picks. The deck
count on the top bar is compared with it, so a card added some other way (an event, a shop, the user
playing) shows up as a mismatch in the log.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .draft import Deck, DeckCard
from .notes import Notes
from .ocr import Line
from .runlog import VERSION

ROOT = Path(__file__).resolve().parent.parent
RUN_FILE = ROOT / "data" / "run.json"


@dataclass
class TopBar:
    hp: int | None = None
    max_hp: int | None = None
    gold: int | None = None
    floor: int | None = None
    floor_x: float | None = None  # where it stands: a relic with more potion slots pushes it to the right
    deck_count: int | None = None
    ascension: int | None = None


def read_top_bar(lines: list[Line], W: int, H: int) -> TopBar:
    t = TopBar()
    for l in lines:
        cx, cy = l.center[0] / W, l.center[1] / H
        if cy > 0.07:
            continue
        txt = l.text.strip()
        m = re.match(r"^(\d{1,3})\s*/\s*(\d{1,3})$", txt)
        if m and cx < 0.2:
            t.hp, t.max_hp = int(m.group(1)), int(m.group(2))
        elif re.match(r"^\d{1,4}$", txt):
            if cx < 0.05:
                t.ascension = int(txt)  # the number on the character badge
            elif 0.17 < cx < 0.26:
                t.gold = int(txt)
            elif 0.39 < cx < 0.62 and (t.floor_x is None or cx < t.floor_x):
                # 0.441 to 0.445 with 3 potion slots, 0.510 with 5; the room and boss icons are right of it
                t.floor, t.floor_x = int(txt), cx
            elif 0.92 < cx < 0.95:
                t.deck_count = int(txt)
    return t


@dataclass
class Run:
    character: str = "Ironclad"
    floor: int = 0
    deck: Deck = field(default_factory=Deck.starter)
    ascension: int = 0
    hp: int = 0
    max_hp: int = 0
    gold: int = 0
    build: str = "flexible"  # the build the LLM is going for
    build_floor: int | None = None  # the floor it committed on (then it sticks)
    drawn_images: list = field(default_factory=list)  # pictures drawn this run (no repeats until all used)
    drawn_floors: list = field(default_factory=list)  # floors whose fresh map got a picture
    reviewed: bool = False  # the LLM wrote this run's lessons (after it ended)
    used_up: list = field(default_factory=list)  # relics that work once and have done so (Lizard Tail)
    deck_stale: bool = False  # cards were transformed unseen: the deck view must be read even if the count fits
    review_tries: int = 0  # reviews begun: one that was cut off is done once more
    review_at: float = 0.0  # when the review that is running now began, else 0
    act: int = 1
    route: list = field(default_factory=list)  # the planned rooms this act: [{"kind", "x", "y"}] in map coordinates
    route_pos: int = 0  # how many planned rooms have been entered
    route_hp: int = 0  # HP and gold when the route was planned (re-plan triggers)
    route_gold: int = 0
    route_map: list = field(default_factory=list)  # the act's map as read: [kind, x, y, rooms above it]
    act_fights: int = 0  # normal fights and elites entered this act before the current plan
    act_elites: int = 0
    act_floor: int = 0  # the floor the act was counted up on
    notes: Notes = field(default_factory=Notes)  # what the LLM is told about the run so far
    floor_ahead: int = 0  # a floor read too far ahead to believe yet (not saved)
    version: str = ""  # the bot's version that began the run (runlog.py)
    just_started: bool = False  # the bot started this run and has not seen its floor yet (not saved)

    def save(self):
        RUN_FILE.parent.mkdir(exist_ok=True)
        RUN_FILE.write_text(json.dumps({"character": self.character, "floor": self.floor, "ascension": self.ascension,
                                        "drawn_images": self.drawn_images, "drawn_floors": self.drawn_floors,
                                        "hp": self.hp, "max_hp": self.max_hp, "gold": self.gold,
                                        "build": self.build, "build_floor": self.build_floor,
                                        "used_up": self.used_up, "deck_stale": self.deck_stale, "reviewed": self.reviewed, "review_tries": self.review_tries,
                                        "review_at": self.review_at, "act": self.act, "route": self.route,
                                        "route_pos": self.route_pos, "route_hp": self.route_hp,
                                        "route_gold": self.route_gold, "route_map": self.route_map,
                                        "act_fights": self.act_fights, "act_elites": self.act_elites,
                                        "act_floor": self.act_floor, "version": self.version,
                                        "notes": self.notes.to_json(),
                                        "deck": self.deck.to_json()}, indent=1), encoding="utf-8")

    @classmethod
    def load(cls) -> "Run":
        try:
            d = json.loads(RUN_FILE.read_text(encoding="utf-8"))
            r = cls(d["character"], d["floor"], Deck.from_json(d["deck"]), d.get("ascension", 0))
            r.drawn_images = d.get("drawn_images", [])
            r.drawn_floors = d.get("drawn_floors", [])
            r.hp, r.max_hp, r.gold = d.get("hp", 0), d.get("max_hp", 0), d.get("gold", 0)
            r.build, r.build_floor = d.get("build", "flexible"), d.get("build_floor")
            r.reviewed, r.used_up = d.get("reviewed", False), d.get("used_up", [])
            r.deck_stale = d.get("deck_stale", False)
            r.review_tries, r.review_at = d.get("review_tries", 0), d.get("review_at", 0.0)
            r.act, r.route, r.route_pos = d.get("act", 1), d.get("route", []), d.get("route_pos", 0)
            r.route_hp, r.route_gold = d.get("route_hp", 0), d.get("route_gold", 0)
            r.route_map = d.get("route_map", [])
            r.act_floor = d.get("act_floor", 0)
            r.notes = Notes(d.get("notes"))
            r.version = d.get("version", "")
            r.act_fights, r.act_elites = d.get("act_fights", 0), d.get("act_elites", 0)
            return r
        except (OSError, ValueError, KeyError):
            return cls()

    def see(self, bar: TopBar) -> str | None:
        """Update from the top bar. Returns a note when something looks off (new run, deck mismatch)."""
        note = None
        before = (self.hp, self.max_hp, self.gold)
        if bar.hp is not None:
            self.hp, self.max_hp = bar.hp, bar.max_hp
        if bar.gold is not None:
            self.gold = bar.gold
        if (self.hp, self.max_hp, self.gold) != before:
            self.save()  # the dashboard shows them
        if bar.ascension is not None and bar.ascension != self.ascension:
            self.ascension = bar.ascension
            self.save()
        if bar.floor is not None and 0 < self.floor < 10 <= bar.floor and 0 <= bar.floor - 10 - self.floor <= 3:
            bar.floor -= 10  # the stairs beside the number were read as a 1 (6 as 16, then 7 as 17, run 14)
        if bar.floor is not None and self.floor and bar.floor > self.floor + 3:
            # A jump of several floors at once is a misread (5 read as 57 once), unless it then goes on like the
            # floors do: some were missed, and the count would stay behind for the rest of the run.
            if not (self.floor_ahead and self.floor_ahead < bar.floor <= self.floor_ahead + 3):
                self.floor_ahead = bar.floor
                bar.floor = None
        if bar.floor is not None and self.just_started and bar.floor > 3:
            bar.floor = None  # a run cannot start there (floor 1 was read as 10 with the map icon beside it)
        if bar.floor is not None:
            # A new run starts at floor 1 or 2 with a starter-sized deck; anything else is a misread
            # (an upgrade screen once read the floor as 0 on floor 26).
            # A drop of up to 3 floors is no new run either: the floor before was read too high (2 read as 3 wiped
            # the deck in the middle of a fight). The bot's own new runs come through new_run().
            starter_sized = bar.deck_count is None or bar.deck_count <= 14
            early = 1 <= bar.floor <= 2 and starter_sized
            new_run = early and self.floor - bar.floor > 3
            if early and 0 < self.floor - bar.floor <= 3:
                self.floor = bar.floor
                self.save()
            if bar.floor < self.floor and not new_run:
                bar.floor = None  # floors only go up within a run: a drop that is not a new run is a misread
        if bar.floor is not None:
            self.floor_ahead = 0
            self.just_started = False
            if bar.floor < self.floor:
                self.deck = Deck.starter(self.character, self.ascension)
                self.drawn_images, self.drawn_floors = [], []
                self.build, self.build_floor = "flexible", None
                self.reviewed, self.review_tries, self.review_at, self.used_up, self.deck_stale = False, 0, 0.0, [], False
                self.notes = Notes()
                self.act, self.act_floor, self.route, self.route_pos, self.route_map = 1, 0, [], 0, []
                note = f"new run (floor {bar.floor} after {self.floor}); deck reset to the starter deck"
            if bar.floor != self.floor:
                self.floor = bar.floor
                self.save()
        if bar.deck_count is not None and bar.deck_count != len(self.deck.cards) and note is None:
            note = f"deck count on screen is {bar.deck_count}, tracked deck has {len(self.deck.cards)}"
        return note

    def new_run(self):
        """A new run was started: starter deck, floor 0, nothing drawn yet."""
        self.deck = Deck.starter(self.character, self.ascension)
        self.floor = 0
        self.just_started = True
        self.version = VERSION
        self.drawn_images, self.drawn_floors = [], []
        self.build, self.build_floor = "flexible", None
        self.reviewed, self.review_tries, self.review_at, self.used_up, self.deck_stale = False, 0, 0.0, [], False
        self.notes = Notes()
        self.act, self.act_floor, self.route, self.route_pos, self.route_map = 1, 0, [], 0, []
        self.save()

    def add(self, name: str, kind: str, text: str, cost: int | None):
        self.deck.cards.append(DeckCard(name, kind, text, cost))
        self.save()
