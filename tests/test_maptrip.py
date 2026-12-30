"""An act on a drawn map that really scrolls: how often the bot moves it (run: python -m tests.test_maptrip).

The game is a stand-in: a tall picture with room icons, dotted paths and rings, of which the "window" shows a part.
"""

import sys
from types import SimpleNamespace as NS

import cv2
import numpy as np

from stsbot import bot as botmod, mapfull, pathplan as pp
from stsbot.bot import Bot
from stsbot.draft import Deck
from stsbot.mapread import KINDS, LEGEND_X, LEGEND_Y, read_map
from stsbot.run import Run

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


W, H, ROWS, GAP = 1280, 720, 15, 0.13
PAPER = (150, 170, 185)
KIND = ["enemy", "unknown", "enemy", "merchant", "elite", "rest", "enemy", "unknown", "treasure", "enemy", "elite",
        "enemy", "unknown", "enemy", "rest"]
rng = np.random.default_rng(4)
ICONS = {k: cv2.resize((rng.random((6, 6)) > 0.35).astype(np.uint8), (16, 16), interpolation=cv2.INTER_NEAREST) for k in KINDS}


class Game:
    """Three lanes going straight up, with a crossing after row 5. `top`: how far the map is scrolled up (0 = bottom)."""

    def __init__(self):
        self.top, self.at, self.wheels, self.clicks, self.lines = 0.0, [], [], 0, 0
        self.high = ROWS * GAP - 0.4  # the furthest it scrolls
        self.rooms = [(r, 0.3 + 0.17 * c + 0.01 * ((r * 3 + c) % 3), KIND[(r + 4 * c) % ROWS if 0 < r < 14 else r])
                      for r in range(ROWS) for c in range(3)]

    def y(self, r):
        return 0.7 - r * GAP + self.top

    def ways(self, i):
        r = self.rooms[i][0]
        return [] if r == ROWS - 1 else [i + 3] + ([i + 4] if r == 5 and i % 3 < 2 else [])

    def open(self):
        return self.ways(self.at[-1]) if self.at else [0, 1, 2]

    def grab(self, win=None):
        img = np.full((H, W, 3), PAPER, np.uint8)
        img[:, : int(0.15 * W)] = img[:, int(0.83 * W):] = (120, 130, 140)

        def icon(kind, x, y, dark, z):
            half = int(8 * z)
            cx, cy = int(x * W), int(y * H)
            if half < cy < H - half:
                m = cv2.resize(ICONS[kind], (2 * half, 2 * half), interpolation=cv2.INTER_NEAREST)
                img[cy - half:cy + half, cx - half:cx + half][m > 0] = (dark,) * 3

        for i, (r, x, kind) in enumerate(self.rooms):
            for j in self.ways(i):
                for t in np.linspace(0.2, 0.8, 9):
                    p = (int((x + (self.rooms[j][1] - x) * t) * W), int((self.y(r) - GAP * t) * H))
                    cv2.circle(img, p, 3, (110,) * 3, -1)
            if i in self.at:
                cv2.circle(img, (int(x * W), int(self.y(r) * H)), int(0.023 * W), (30,) * 3, 6)
        for i, (r, x, kind) in enumerate(self.rooms):
            icon(kind, x, self.y(r), 30 if i in self.open() or i in self.at else 100, 1.55)
        for k in KINDS:
            icon(k, LEGEND_X, LEGEND_Y[k], 30, 1.0)
        return img

    def wheel(self, win, notches):
        self.wheels.append(notches)
        self.top = min(self.high, max(0.0, self.top + notches / mapfull.NOTCHES * mapfull.STEP))

    def click(self, win, x, y):
        if (x, y) == mapfull.CLEAR_BUTTON:
            return
        for i in self.open():
            if abs(self.rooms[i][1] - x) < 0.02 and abs(self.y(self.rooms[i][0]) - y) < 0.03:
                self.at.append(i)
                self.clicks += 1
                self.top = min(self.high, max(0.0, self.rooms[i][0] * GAP - 0.1))  # opens again around the player

    def polyline(self, win, line, step_time=0, right=True):
        self.lines += 1


game = Game()
fake = NS(wheel=game.wheel, click=game.click, polyline=game.polyline, move=lambda *a: None)
botmod.inputs, botmod.grab = fake, game.grab
botmod.pause = mapfull.pause = lambda s: None
Run.save = lambda self: None
said = []


def new_bot():
    b = Bot.__new__(Bot)
    b.state = Run(floor=1, hp=80, max_hp=80, gold=100, deck=Deck.starter())
    b.win, b.mapping, b.route_line, b.use_llm, b.to_shop, b.play = None, "plan", True, False, False, True
    b.force_replan = b.room_closed = False
    b.route_failures = b.map_tries = 0
    b.line_to = None
    b.say, b.log, b.move, b.save_shot = said.append, lambda **k: None, lambda *a: None, lambda *a: None
    b.guard = b.remember_pointer = lambda: None
    b.frame = game.grab
    return b


def turns():
    """How often the scrolling changed direction, and how many times the wheel was used."""
    signs = [w > 0 for w in game.wheels]
    return sum(a != b for a, b in zip(signs, signs[1:])), len(game.wheels)


b = new_bot()
check("the first room of the act is entered", (b.route_step(read_map(game.grab())), game.clicks), (True, 1))
check("the whole act is kept, with its paths", (len(b.state.route_map), sum(len(q[3]) for q in b.state.route_map)), (45, 44))
check("the map is read once: a look down, up, and back", turns()[0], 2)
check("the line is drawn as far as the screen shows it", 2 <= game.lines <= 5, True)

moves, replans = [], 0
for room in range(2, ROWS + 1):
    b.state.floor += 1
    if room == 8:
        b.state.hp = 40  # below 75%: a new plan, as after an elite
    game.wheels.clear()
    before = len(said)
    b.route_step(read_map(game.grab()))
    replans += sum("planning from the map read before" in x for x in said[before:])
    moves.append(len(game.wheels))
check("every room up to the boss is entered", game.clicks, ROWS)
check("new plans were made on the way", replans >= 2, True)
import json
check("the map can be saved with the run", json.loads(json.dumps(b.state.route_map)), b.state.route_map)
check("and none of them moved the map", moves, [0] * (ROWS - 1))
check("the line went on to the last room", game.lines >= ROWS - 1, True)

# The map stands far from the player: straight there, in one go.
for far, sign in ((game.high, -1), (0.0, 1)):
    game.at, game.top, b = game.at[:7], far, new_bot()
    b.state.floor = 7
    r = game.rooms
    b.state.route_map = [[k, x, 0.7 - row * GAP, game.ways(i)] for i, (row, x, k) in enumerate(r)]
    b.state.route = [{"kind": r[i][2], "x": r[i][1], "y": 0.7 - r[i][0] * GAP} for i in [*game.at, *game.open()[:1]]]
    b.state.route_pos = 7
    game.wheels.clear()
    clicks = game.clicks
    b.walk_route()
    check(f"off screen ({'above' if sign > 0 else 'below'}): one move to it", ([w * sign > 0 for w in game.wheels], game.clicks - clicks),
          ([True], 1))

# A saved map that does not fit is not used.
img = game.grab()
here = read_map(img).rooms
good = [[k, x, 0.7 - row * GAP, game.ways(i)] for i, (row, x, k) in enumerate(game.rooms)]
check("the saved map fits its own screen", mapfull.from_saved(good, here, game.top) is not None, True)
check("not another act's", mapfull.from_saved([[k, x + 0.06, y, u] for k, x, y, u in good], here, game.top), None)
check("not one without paths (saved by an older version)", mapfull.from_saved([q[:3] for q in good], here, game.top), None)
check("not when the screen cannot be placed", mapfull.from_saved(good, here, None), None)

print(f"test_maptrip: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
