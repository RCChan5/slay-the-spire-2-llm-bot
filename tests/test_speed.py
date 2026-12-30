"""The speed helpers with fake frames (run: python -m tests.test_speed): the hover wait and the icons
remembered as unnamed for the fight."""

import sys
import time

import cv2
import numpy as np

from stsbot.bot import Bot
from stsbot import status
from stsbot.status import StatusBook

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


class FakeScreen:
    """Frames that change at `change_at` seconds and settle at `settle_at`."""

    def __init__(self, change_at, settle_at):
        self.t0 = time.time()
        self.change_at, self.settle_at = change_at, settle_at

    def __call__(self):
        t = time.time() - self.t0
        img = np.zeros((180, 320, 3), np.uint8)
        if t >= self.settle_at:
            img[:] = 200
        elif t >= self.change_at:
            img[:] = 60 + int((t - self.change_at) * 1000) % 120  # moving
        return img


b = Bot.__new__(Bot)
b.frame = FakeScreen(0.15, 0.3)
t = time.time()
b.hover_wait((0, 1, 0, 1), timeout=1.5)
took = time.time() - t
check("waits for the change and returns once still (not the full timeout)", 0.3 <= took < 0.7, True)

b.frame = FakeScreen(9, 9)  # nothing ever changes
t = time.time()
b.hover_wait((0, 1, 0, 1), timeout=0.5)
check("no change: gives up at the timeout", 0.45 <= time.time() - t < 0.8, True)

book = StatusBook()
book.icons = {}
img = np.random.default_rng(1).integers(0, 255, (1440, 2560, 3), dtype=np.uint8)
check("an icon not seen yet is not unknown", book.is_unknown(img, 0.3, 0.74), False)
book.mark_unknown(img, 0.3, 0.74)
check("an unnamed icon is remembered", book.is_unknown(img, 0.3, 0.74), True)
check("a different icon is not taken for it", book.is_unknown(img, 0.6, 0.74), False)

from stsbot import bot as botmod
from types import SimpleNamespace as NS

b4 = Bot.__new__(Bot)
b4.watch = botmod.TurnWatch()
b4.play, b4.text_turn, b4.say, damage, hovers = True, 1, lambda m: None, 6, []
b4.text_cache = {("Strike", (), ((), False)): ("Attack", "Deal 6 damage."), ("Bash", (), ((), False)): ("Attack", "Deal 8 damage. Apply 2 Vulnerable.")}
b4.text_last, b4.text_proof = {}, {}
def hover(c, card):
    hovers.append(card.name)
    b4.text_cache[b4.text_key(c, card)] = ("Attack", f"Deal {damage} damage.")
    return b4.text_cache[b4.text_key(c, card)]
b4.card_text = hover
hand = [NS(name="Defend"), NS(name="Strike"), NS(name="Bash")]
b4.recheck_texts(NS(turn=2, hand=hand, statuses={}, double_in=None))
check("same damage next turn: the kept texts stay", (hovers, len(b4.text_cache)), (["Strike"], 2))
damage = 4
b4.recheck_texts(NS(turn=2, hand=hand, statuses={}, double_in=None))
check("checked once a turn", len(hovers), 1)
b4.recheck_texts(NS(turn=3, hand=hand, statuses={}, double_in=None))
check("Shrink: less damage, so every card is read again", list(b4.text_cache.values()), [("Attack", "Deal 4 damage.")])

# Texts after Strength changed: one card is hovered as proof, the others are worked out (run 16 hovered the whole hand).
from stsbot.cardtext import derive, shown  # noqa: E402
from stsbot.ocr import Line  # noqa: E402

check("numbers on cards", [shown(6, 2, False), shown(6, 2, True), shown(5, -7, False)], [8, 6, 0])
check("Strength and Weak on an attack that also blocks", derive("Attack", "Gain 5 Block. Deal 5 damage.", {}, {"Strength": 3, "Weak": 1, "Frail": 2},
                                                                "Gain 5 Block.\nDeal 5 damage."), ("Gain 3 Block. Deal 6 damage.", {"damage", "block"}))
check("no numbers that change", derive("Power", "Gain 2 Strength.", {}, {"Strength": 3}, "Gain 2 Strength."), ("Gain 2 Strength.", set()))
check("these are hovered", [derive(k, t, b, {"Strength": 3}, p) for k, t, b, p in (
    ("Attack", "Deal 14 damage. Strength affects this card 3 times.", {}, "Deal 14 damage. Strength affects this card 3 times."),
    ("Attack", "Deal 9 damage.", {}, "Deal 6 damage."), ("Attack", "", {}, "Deal 6 damage."),
    ("Attack", "Deal damage equal to your Block. (Deals 7 damage)", {}, "Deal damage equal to your Block."))], [None] * 4)

TEXTS = {"Strike": ("Attack", "Deal {} damage.", 6), "Anger": ("Attack", "Deal {} damage. Add a copy of this card into your Discard Pile.", 6),
         "Defend": ("Skill", "Gain {} Block.", 5), "Inflame": ("Power", "Gain 2 Strength.", 0)}


def looks(*strengths, really=None, double=()):
    """The cards hovered at each look at the hand, and the last texts. really: the Strength the game counts, if the one read
    is wrong (a minus that is not seen). double: the looks at which a relic doubles block."""
    b, out = Bot.__new__(Bot), []
    b.play, b.watch, b.text_cache, b.text_last, b.text_proof = True, botmod.TurnWatch(), {}, {}, {}
    b.move = lambda x, y: out[-1].append(names[round(x * 10)])
    b.hover_wait = lambda *a, **k: np.zeros((100, 100, 3), np.uint8)
    names, strength = list(TEXTS), 0

    def read(crop):
        kind, text, base = TEXTS[out[-1][-1]]
        n = base + (strength if kind == "Attack" else 0)
        return [Line(kind, (40, 0, 20, 5), 1.0), Line(text.format(n), (10, 8, 80, 5), 1.0)]
    b.ocr = NS(read=read)
    real = botmod.cx.available, botmod.cx.card, botmod.cx.proper_name
    botmod.cx.available, botmod.cx.proper_name = lambda: True, lambda n: n
    botmod.cx.card = lambda n: {"name": n, "type": TEXTS[n][0], "text": TEXTS[n][1].format(TEXTS[n][2])}
    for s in strengths:
        out.append([])
        strength = s if really is None or not s else really
        c = NS(statuses={"Strength": s} if s else {}, double_in=0 if len(out) - 1 in double else None)
        texts = [b.card_text(c, NS(name=n, x=i / 10, y=0.8))[1] for i, n in enumerate(names)]
    botmod.cx.available, botmod.cx.card, botmod.cx.proper_name = real
    return out, texts[:2]


check("Strength 1, then 3: one attack is hovered each time", looks(0, 1, 3),
      ([["Strike", "Anger", "Defend", "Inflame"], ["Strike"], ["Strike"]],
       ["Deal 9 damage.", "Deal 9 damage. Add a copy of this card into your Discard Pile."]))
check("block doubled by a relic: only the block card is hovered", looks(0, 0, double=(1,))[0][1], ["Defend"])
check("the proof does not fit: every attack is hovered", looks(0, 2, really=-2)[0][1], ["Strike", "Anger"])

botmod.find_game = lambda: botmod.GameWindow(1, "g", 0, 0, 1920, 1080)
botmod.set_state = lambda *a: None
tries = []
for asked in (True, False):  # stopping after --turns must not end with the LLM pressing something
    b3 = Bot.__new__(Bot)
    b3.play = b3.use_llm = False
    b3.max_turns, b3.turns_played, b3.finished, b3.last_stop = 1, 1, False, ""
    b3.say = lambda m: None
    b3.try_unstick = lambda why: tries.append(why) and False
    if not asked:
        b3.step = lambda: True
    b3.run()
check("the LLM is asked to unstick only when the bot did not stop as asked", len(tries), 1)
from stsbot.ocr import Line
dings = []
botmod.ding = lambda: dings.append(1)
b2 = Bot.__new__(Bot)
b2.play, b2.use_ding, b2.same_sig, b2.dinged = True, True, None, False
b2.use_llm, b2.unstick_tries, b2.unstick_tried = False, 0, []
b2.say = b2.log = lambda *a, **k: None
lines = [Line("End Turn 3", (2000, 1200, 100, 30), 1.0), Line("12:01", (2000, 20, 50, 20), 1.0)]
b2.watch_progress(lines, 1440, "combat")
b2.same_since -= botmod.STUCK_SECS + 1
b2.watch_progress([lines[0], Line("12:59", (2000, 20, 50, 20), 1.0)], 1440, "combat")
check("the same screen for too long dings (the clock in the top bar does not count as a change)", len(dings), 1)
b2.watch_progress(lines, 1440, "combat")
check("it dings once per stuck spell", len(dings), 1)
b2.watch_progress([Line("End Turn 4", (2000, 1200, 100, 30), 1.0)], 1440, "combat")
b2.same_since -= 10
b2.watch_progress([Line("End Turn 4", (2000, 1200, 100, 30), 1.0)], 1440, "combat")
check("a change starts the clock again", len(dings), 1)

from stsbot import unstick, llm as _llm
L2 = [Line("Abandon Run", (1000, 700, 200, 30), 1.0), Line("Proceed", (2200, 1080, 150, 40), 1.0),
      Line("12:00", (2000, 20, 50, 20), 1.0)]
cands = unstick.candidates(L2, 2560, 1440)
descs = [d for d, _ in cands]
check("unstick never offers abandoning the run", any("Abandon" in d for d in descs), False)
check("unstick offers on-screen text, the usual buttons and Escape",
      (any("Proceed" in d for d in descs), any("check mark" in d for d in descs), cands[-1][1]), (True, True, "esc"))
check("the top bar (clock, HP) is not offered", any("12:00" in d for d in descs), False)
L3 = L2 + [Line("Skip", (1200, 1200, 100, 40), 1.0)]
on_map = [d for d, _ in unstick.candidates(L3, 2560, 1440, "map")]
check("on the map: no Escape and no blind click in the middle", [d for d in on_map if "Escape" in d or "middle of" in d], [])
check("at an open chest: no Skip", [d for d, _ in unstick.candidates(L3, 2560, 1440, "treasure_open") if "Skip" in d], [])
from stsbot.screen import screen_kind
MENU = [Line(t, (1200, y, 200, 40), 1.0) for t, y in (("Resume", 575), ("Settings", 680), ("Give Up", 790), ("Save and Quit", 895))]
LEGEND = [Line("Legend", (2100, 480, 100, 30), 1.0), Line("Unknown", (2200, 540, 100, 30), 1.0)]
check("the pause menu over the map", (screen_kind(LEGEND + MENU, 2560, 1440), screen_kind(LEGEND, 2560, 1440)), ("paused", "map"))

# Dream Catcher, run 23: its card opens over the campfire, which shows through
from stsbot.screen import read_card_choice, without_campfire
FIRE = [Line(t, (int(x * 1920) - 40, int(y * 1080) - 10, 80, 20), 1.0) for t, x, y in (("What shall I do?", 0.5, 0.25), ("Rest", 0.44, 0.42), ("Smith", 0.56, 0.42))]
OVER = [Line(t, (int(x * 1920) - 40, int(y * 1080) - 10, 80, 20), 1.0) for t, x, y in (
    ("Choose a Card", 0.5, 0.2), ("Blood Wall", 0.35, 0.38), ("Skill", 0.35, 0.53), ("Anger", 0.45, 0.38), ("Attack", 0.45, 0.53),
    ("Molten Fist", 0.57, 0.38), ("Attack", 0.57, 0.53), ("Skip", 0.5, 0.8))]
LOOT = [Line(t, (900, y, 120, 20), 1.0) for t, y in (("Loot!", 250), ("Add a card to your deck.", 420), ("Proceed", 800))]
check("the campfire, and what opens over it", [screen_kind(x, 1920, 1080) for x in (FIRE, FIRE + LOOT, FIRE + OVER)], ["campfire", "loot", "card_choice"])
check("its labels are no cards", [o.name for o in read_card_choice(without_campfire(FIRE + OVER), 1920, 1080)], ["Blood Wall", "Anger", "Molten Fist"])
check("nor rewards", [l.text for l in without_campfire(FIRE + LOOT)], ["Loot!", "Add a card to your deck.", "Proceed"])

PAEL = [("You must quell your flames.", 0.425, 0.629), ("Father can free you...", 0.407, 0.658), ("Pael's Tears", 0.321, 0.726),
        ("If you end your turn with unspent , gain an additional next turn.", 0.469, 0.755), ("Pael's Tooth", 0.322, 0.814),
        ("Remove 5 cards from your Deck. After each combat, randomly add 1 back Upgraded.", 0.498, 0.844),
        ("Pael's Blood", 0.321, 0.902), ("PAEL", 0.062, 0.921),
        ("At the start of your turn, draw 1 additional card.", 0.407, 0.931), ("Melting Dragon", 0.062, 0.954)]
real_cx, texts = botmod.cx, {t: PAEL[i + 1][0] for i, (t, _, _) in enumerate(PAEL) if t.startswith("Pael's")}
botmod.cx = NS(available=lambda: True, relic=lambda n: {"name": n, "text": texts[n], "offered_by": "Pael"} if n in texts else None)
pael = [Line(t, (int(x * 1867) - 50, int(y * 1050) - 10, 100, 20), 1.0) for t, x, y in PAEL]
offers = botmod.ancient_offers(pael, 1867, 1050)
check("an Ancient's three relics", [o.title for o in offers], ["Pael's Tears", "Pael's Tooth", "Pael's Blood"])
wing = {"Pael's Tears": "Gain energy.", "Pael's Wing": "You may sacrifice card rewards to Pael."}
texts.update(wing)
winged = [Line(t, (800, int(y * 1050), 100, 20), 1.0) for t, y in (("Pael's Tears", 0.726), (wing["Pael's Tears"], 0.755),
          ("Pael's Wing", 0.814), (wing["Pael's Wing"], 0.844))]
check("an Ancient whose gift speaks of card rewards", (screen_kind(winged, 1867, 1050),
      [o.title for o in botmod.ancient_offers(winged, 1867, 1050)]), ("reward", ["Pael's Tears", "Pael's Wing"]))
check("no Ancient on another screen", botmod.ancient_offers(pael[:3], 1867, 1050), [])
b5, asked, clicked = Bot.__new__(Bot), [], []
b5.play, b5.win, b5.say, b5.grid_tries, b5.state = True, None, lambda m: None, (-1, "", 0), NS(floor=18)
b5.guard = b5.remember_pointer = lambda: None
b5.move = lambda *a: None
b5.pick_relic = lambda relics, place, **k: asked.append([n for n, _ in relics]) or 1
real_inputs, botmod.inputs = botmod.inputs, NS(click=lambda win, x, y: clicked.append(round(y, 2)))
b5.ancient_step(offers)
botmod.inputs, botmod.cx = real_inputs, real_cx
check("removing 5 cards at once is left out; the pick is clicked", (asked, clicked), ([["Pael's Tears", "Pael's Blood"]], [0.9]))

from stsbot.draft import Deck
from stsbot.mapread import Room, ancient_point
paper = np.full((1050, 1867, 3), (110, 140, 160), np.uint8)
above = [Room("enemy", x, 0.45, 0.9) for x in (0.35, 0.5, 0.65)]
check("no Ancient below the first rooms", ancient_point(paper, above), None)
paper[650:840, 850:1050] = 20
spot = ancient_point(paper, above)
check("the Ancient at the bottom", spot is not None and abs(spot[0] - 0.509) < 0.01 and abs(spot[1] - 0.71) < 0.01, True)

tent = np.full((1050, 1867, 3), (110, 140, 160), np.uint8)  # thin lines (act 2 of run 11)
for d in range(0, 200, 25):
    tent[650:840, 850 + d:853 + d] = tent[650 + d * 187 // 200:653 + d * 187 // 200, 850:1028] = 20
spot = ancient_point(tent, above)
check("an Ancient drawn in thin lines", spot is not None and abs(spot[0] - 0.503) < 0.01 and abs(spot[1] - 0.71) < 0.01, True)


def act_start(rooms, looks, parked=None, bottom=None):
    """A map with no current room and no Ancient: what each look does. parked: the rooms once the mouse is off the map;
    bottom: the rooms once it is scrolled down."""
    b, out = Bot.__new__(Bot), []
    b.play, b.draw, b.mapping, b.use_route, b.win, b.last_room = True, False, "plan", False, None, ""
    b.map_tries, b.no_start, b.room_unfinished = 0, 0, (-1, 0)
    b.state = NS(floor=18, hp=80, max_hp=80, gold=278, ascension=0, deck=Deck.starter(), drawn_floors=[], route=[], route_pos=0)
    now = [rooms]
    b.say, b.log = lambda m: None, lambda **k: None
    b.move = lambda *a: now.__setitem__(0, parked or now[0])
    b.frame = b.guard = b.remember_pointer = lambda: None
    b.read_relics = b.read_boss = lambda img: None
    saved = {n: getattr(botmod, n) for n in ("read_map", "ancient_point", "pause", "inputs", "mapfull")}
    botmod.mapfull = NS(to_bottom=lambda *a, **k: (out.append("down"), now.__setitem__(0, bottom)))
    botmod.read_map, botmod.ancient_point = lambda img: NS(rooms=now[0], current=None), lambda *a: None
    botmod.pause = lambda s: None
    botmod.inputs = NS(click=lambda win, x, y: out.append((x, round(y, 2))))
    for _ in range(looks):
        try:
            if not b.map_step(None, [], 1867, 1050):
                out.append("look again")
        except botmod.Stuck:
            out.append("stuck")
    for n, v in saved.items():
        setattr(botmod, n, v)
    return out


check("no start found: look again, click where it stands, then stuck", act_start(above, 4), ["look again", (0.512, 0.71), (0.512, 0.71), "stuck"])
dark = [*above[:-1], Room(above[-1].kind, above[-1].x, above[-1].y, 0.9, reachable=True)]
check("a room that looks open only under the mouse", act_start(dark, 2, parked=above), ["look again", (0.512, 0.71)])
check("a new act's map that is scrolled up: down first", act_start([Room("shop", 0.5, 0.9, 0.9)], 2, bottom=above),
      ["down", "look again", (0.512, 0.71)])


def bath(hp, leave=True, damage=14):
    """Abyssal Baths after the first dip: one option with a text, and the way out with only a title."""
    b, out = Bot.__new__(Bot), []
    texts = [("Abyssal Baths", 0.7, 0.23), ("Linger", 0.7, 0.62), (f"Gain 2 Max HP. Take {damage} damage.", 0.7, 0.65)]
    texts += [("Exit Baths", 0.7, 0.75)] if leave else []
    lines = [Line(t, (int(x * 1867) - 60, int(y * 1050) - 10, 120, 20), 1.0) for t, x, y in texts]
    b.play, b.use_llm, b.win, b.event_seen, b.event_clicks = True, False, None, ("Abyssal Baths", 1), (None, [])
    b.state = NS(hp=hp, max_hp=80, floor=3, deck=Deck.starter(), save=lambda: None, notes=NS(choice=lambda *a: None))
    b.say, b.log, b.move = lambda m: None, lambda **k: out.append(k["pick"]), lambda *a: None
    b.guard = b.remember_pointer = lambda: None
    b.event_story, b.track_event_card = lambda *a: "", lambda *a: None
    saved = botmod.inputs, botmod.pause
    botmod.inputs, botmod.pause = NS(click=lambda *a: None), lambda s: None
    try:
        b.event_step(None, lines, 1867, 1050)
    except botmod.Stuck:
        out.append("stuck")
    botmod.inputs, botmod.pause = saved
    return out


check("the way out of an event that hurts is seen", [bath(60), bath(10), bath(10, leave=False), bath(60, damage=3)],
      [["Exit Baths"], ["Exit Baths"], ["stuck"], ["Linger"]])


def belt(clicks):
    """Endless Conveyor without gold: the option clicked at each look; the page never changes."""
    b, out = Bot.__new__(Bot), []
    lines = [Line(t, (int(x * 1867) - 60, int(y * 1050) - 10, 120, 20), 1.0) for t, x, y in (
        ("Endless Conveyor", 0.7, 0.23), ("Broke", 0.7, 0.62), ("Upgrade a card. Gain a relic.", 0.7, 0.65), ("Leave", 0.7, 0.75), ("Nothing happens.", 0.7, 0.78))]
    b.play, b.use_llm, b.win, b.event_seen, b.event_clicks = True, False, None, ("Endless Conveyor", 2), (None, [])
    b.state = NS(hp=60, max_hp=80, floor=3, deck=Deck.starter(), save=lambda: None, notes=NS(choice=lambda *a: None))
    b.say, b.log, b.move = lambda m: None, lambda **k: out.append(k["pick"]), lambda *a: None
    b.guard = b.remember_pointer = lambda: None
    b.event_story, b.track_event_card = lambda *a: "", lambda *a: None
    saved = botmod.inputs, botmod.pause
    botmod.inputs, botmod.pause = NS(click=lambda *a: None), lambda s: None
    for _ in range(clicks):
        b.event_step(None, lines, 1867, 1050)
    botmod.inputs, botmod.pause = saved
    return out


check("run 14: an option that cannot be clicked is left out after two tries", belt(3), ["Broke", "Broke", "Leave"])


def boxes(*texts):
    return [Line(t, (int(x * 1867) - 60, int(y * 1050) - 10, 120, 20), 1.0) for t, x, y in texts]


KEY = [("You come upon a faintly glowing key and go to pick it up.", 0.5, 0.2), ("This person looks like bad news.", 0.5, 0.25),
       ("Return the Key", 0.117, 0.75), ("Gain 100 Gold.", 0.117, 0.78), ("Keep the Key", 0.11, 0.846),
       ("Fight to obtain the Key.", 0.12, 0.876)]
key = boxes(*KEY)
check("run 13: an event with its boxes at the bottom left", (botmod.low_event(key, 1867, 1050)[:21], [o.title for o in botmod.read_options(
    key, 1867, 1050, botmod.LOW_EVENT)]), ("You come upon a faint", ["Return the Key", "Keep the Key"]))
check("not in a fight, nor without a story", [botmod.low_event(boxes(*t), 1867, 1050) for t in (KEY + [("50/80", 0.25, 0.7)], KEY[2:])], ["", ""])
check("its way on", [botmod.low_proceed(boxes(("Proceed", x, 0.86)), 1867, 1050) for x in (0.1, 0.89)], [True, False])

import dataclasses
from stsbot.screen import last_row, read_card_choice
grid = [("Choose acard to put on top ofyour Draw Pile.", 0.5, 0.96)]
for y, row in ((0.172, ("Bash", "Anger")), (0.521, ("Defend", "Strike")), (0.87, ("Twin Strike", "Defend"))):
    for x, n in zip((0.195, 0.341), row):
        grid.append((n, x, y))
        if y < 0.8:
            grid += [("Attack", x, y + 0.146), ("Deal 8", x, y + 0.2), ("damage.", x, y + 0.305)]
pile = read_card_choice(boxes(*grid), 1867, 1050)
check("run 13: a prompt without its spaces, and no scraps for names", sorted(o.name for o in pile), ["Anger", "Bash", "Defend", "Strike"])
check("and the row cut off at the bottom", [o.name for o in last_row(boxes(*grid), pile, 1867, 1050)], ["Twin Strike", "Defend"])
raised = [o if o.name != "Bash" else dataclasses.replace(o, y=0.14) for o in pile] + [dataclasses.replace(pile[0], x=0.487, y=0.172)]
check("also with a card raised by the pointer", len(last_row(boxes(*grid), raised, 1867, 1050)), 2)
check("no such row under a card reward", last_row(boxes(("Bash", 0.3, 0.87)), pile[:1], 1867, 1050), [])
check("the prompt without its spaces is no card reward", screen_kind(boxes(grid[0]), 1867, 1050), "unknown")

# An intent tooltip that was not read must not turn an attack into "nothing is attacking".
from stsbot.screen import Combat as _C, Enemy as _E, parse_intent_tooltip
check("intent tooltips: attack, other, unread", [parse_intent_tooltip(t)[0] for t in (
    "Aggressive This enemy intends to Attack for 15 damage.", "This enemy intends to gain Block.", "", "Bowlbug",
    "Sleeping zz This enemy is doing nothing this turn. Slumber Awakens upon taking attack damage 3 times.")],
      [True, False, None, None, False])
check("a power's text beside it is no intent", [parse_intent_tooltip(t) for t in (
    "Increases attack damage by 2. 203/379 Knowledge Demon", "Thorns Deals 5 damage when attacked.",
    "Strength Increases attack damage by 2. Aggressive This enemy intends to Attack for 7 damage 3 times.")],
      [(None, 0, 1), (None, 0, 1), (True, 7, 3)])
check("a cut-off tooltip of an attack", parse_intent_tooltip("s to Attack 14/140 Terror Eel"), (True, 0, 1))
check("cut off within Attack", parse_intent_tooltip("20 Aggressive This enemy intends to At"), (True, 0, 1))  # Crusher, run 16


def blind(looks, last_turn=3, name="Bowlbug"):
    """Looks at a fight in which no enemy is read: what the bot does each time, and the enemies it then counts on."""
    b = Bot.__new__(Bot)
    b.name_cache, b.blind, b.fighting, b.say = {(0.7, 20): name}, 0, True, lambda m: None
    b.last_fight = _C(46, 88, 0, 3, 3, last_turn, [], [_E(4, 20, 0.7, 0.7, 15, 1), _E(0, 20, 0.5, 0.7)])
    out = []
    for _ in range(looks):
        c = _C(46, 88, 0, 3, 3, 4, [], [])
        out.append(b.nobody_there(c))
    return out, [(e.hp, e.incoming) for e in c.enemies]


botmod.pause = lambda s: None
check("no enemy read: three more looks, then the last one's", [blind(1), blind(4), blind(4, last_turn=1), blind(1, name="Waterfall Giant")],
      [([True], []), ([True] * 3 + [False], [(4, 0)]), ([True] * 3 + [False], []), ([False], [])])
real_red = botmod.red_icon


def incoming_of(red, *texts, later=()):
    b, answers = Bot.__new__(Bot), list(texts)
    b.play, b.intent_cache, b.intent_seen, b.say, b.log = True, {}, {}, lambda m: None, lambda **k: None
    b.clear_intents, b.intent_read = {}, None
    b.watch = NS(cards=1)  # in the middle of a turn
    b.tooltip = lambda *a: answers.pop(0)
    b.move, b.frame, b.crop_read = lambda *a: None, lambda: None, lambda *a: list(later)
    botmod.red_icon = lambda *a: red
    for _ in range(2):  # the second time from the cache
        foe = _E(50, 50, 0.48, 0.7, 15, 1, intent_pos=(0.484, 0.528))
        b.intent_details(None, _C(46, 88, 0, 3, 3, 1, [], [foe]))
    botmod.red_icon = real_red
    return foe.incoming, len(answers)


check("unread twice: the number counts", incoming_of(True, "", ""), (15, 0))
check("unread once, then read", incoming_of(True, "", "intends to Attack for 12 damage 2 times"), (24, 0))
check("a red icon beats another tooltip", incoming_of(True, "intends to gain Block", "intends to gain Block"), (15, 0))
check("a block intent is still no attack", incoming_of(False, "intends to gain Block", "never asked"), (0, 1))
check("a number that stays beside a shield is an attack (Aeonglass, run 16)",
      incoming_of(False, "Defensive This enemy intends to Block", "never asked", later=[("15", 0.484, 0.528)]), (15, 1))



check("a number that stays beside a buff is one too (Waterfall Giant, 2026-12-29)",
      incoming_of(False, "Strategic This enemy intends to use a Buff", later=[("15", 0.484, 0.528)]), (15, 0))
check("but not beside an enemy that does nothing",
      incoming_of(False, "Sleeping This enemy is doing nothing this turn", later=[("15", 0.484, 0.528)]), (0, 0))
check("no tooltip, not red, but the number stays: an attack", incoming_of(False, "", "30X", "", "30X", later=[("30", 0.484, 0.528)])[0], 30)
check("a power's damage beside the intent is not the intent's", [parse_intent_tooltip(t) for t in (
    "Aggressive This enemy intends to Steam Eruption deals 51 damage. Attack for 30 damage.",
    "This enemy intends to Buff. Steam Eruption When it dies, deals 51 damage",
    "intends to use a am Eruption en killed, deals 39 damage he end of your next turn. n Attacks for 2 turns. 91/240 Waterfall Giant",
    "intends to use a uff. team Eruption deals 51 damage om Attacks for 1 turn. 39/240")],
      [(True, 30, 1), (False, 0, 1), (False, 0, 1), (False, 0, 1)])
b = Bot.__new__(Bot)
b.shop_floor, b.shop_tries, b.shop_opens, b.boss_looks, b.loot_clicks = 4, (4, 2), 1, {1: 2}, {"Gold": 1}
b.forget_rooms()
check("a new run forgets the last one's shop", (b.shop_floor, b.shop_tries[0], b.shop_opens, b.boss_looks, b.loot_clicks), (-1, -1, 0, {}, {}))


check("nor are the words of its powers", [parse_intent_tooltip(t)[0] for t in (
    "intends to give you 3 Status cards Strength Increases attack damage by 4", "intends to summon Monsters. Weak Attacks deal 25% less",
    "intends to apply a Debuff. When hit by an Attack, add 1 Dazed", "intends to Attack Strength Increases attack damage by 2")],
      [False, False, False, True])


def after_popup(later, sure=None):
    """A pop-up "9" of the bot's own hit is read as the intent; `later` is what shows when it is gone."""
    b = Bot.__new__(Bot)
    b.play, b.intent_cache, b.intent_seen, b.say, b.log, b.move = True, {}, {}, lambda m: None, lambda **k: None, lambda *a: None
    b.clear_intents, b.intent_read = ({(1, 0.48): sure} if sure else {}), None
    b.watch = NS(cards=1)  # in the middle of a turn
    b.tooltip, b.frame, b.crop_read = lambda *a: "Z Z", lambda: None, lambda *a: later
    botmod.red_icon = lambda img, nx, ny: abs(ny - 0.528) < 0.001 and nx > 0.48
    real_pause, botmod.pause = botmod.pause, lambda s: None
    foe = _E(50, 50, 0.48, 0.7, 9, 1, intent_pos=(0.47, 0.45))
    b.intent_details(None, _C(46, 88, 0, 3, 3, 1, [], [foe]))
    botmod.red_icon, botmod.pause = real_red, real_pause
    return foe.incoming


check("a damage number floats off, the enemy sleeps: nothing to block", after_popup([]), 0)
check("a damage number floats off, the intent shows again", after_popup([("4x2", 0.484, 0.528)]), 8)
check("a damage number hides the intent read before", after_popup([], (15, 1)), 15)


def map_choice(rooms, tries=0, unfinished=0):
    """What the bot clicks on a map with no room to enter, while the campfire's Proceed shows through."""
    b, clicks = Bot.__new__(Bot), []
    b.play, b.draw, b.mapping, b.use_route, b.win, b.last_room = True, False, "plan", False, None, ""
    b.map_tries, b.room_unfinished = tries, (16, unfinished)
    b.state = NS(floor=16, hp=80, max_hp=80, gold=278, ascension=0, deck=Deck.starter(), drawn_floors=[])
    b.say, b.log, b.move = lambda m: None, lambda **k: None, lambda *a: None
    b.frame = b.guard = b.remember_pointer = lambda: None
    b.read_relics = lambda img: None
    b.read_boss = lambda img: None
    b.press = lambda point, wait: clicks.append("back")
    saved = {n: getattr(botmod, n) for n in ("read_map", "boss_point", "pause", "inputs", "mapfull")}
    botmod.read_map, botmod.boss_point = lambda img: NS(rooms=rooms, current=0), lambda img: (0.492, 0.391)
    botmod.pause = lambda s: None
    botmod.inputs = NS(click=lambda win, x, y: clicks.append((x, y)))
    botmod.mapfull = NS(MAX_STEPS=3, scroll_by=lambda *a, **k: None, same_view=lambda a, b: True)
    try:
        b.map_step(None, [Line("Proceed", (1620, 780, 100, 40), 1.0)], 1867, 1050)
    finally:
        for n, v in saved.items():
            setattr(botmod, n, v)
    return clicks


fire = Room("rest", 0.651, 0.633, 0.9, visited=True)
check("the last campfire: on to the boss", map_choice([fire, Room("rest", 0.4, 0.647, 0.9)]), [(0.492, 0.391)])
check("another campfire drawn a little higher is in the same row (run 23)",
      map_choice([Room("rest", 0.45, 0.678, 0.9), Room("rest", 0.6, 0.634, 0.9)]), [(0.492, 0.391)])
check("the boss click did nothing: back to the campfire", map_choice([fire], tries=1), ["back"])
check("rooms above that cannot be entered: back to the campfire", map_choice([fire, Room("elite", 0.5, 0.4, 0.9)]), ["back"])

stuck_map = [fire, Room("elite", 0.5, 0.4, 0.9)]
check("sent back to the room three times: the boss once", map_choice(stuck_map, unfinished=3), [(0.492, 0.391)])
try:
    after = map_choice(stuck_map, unfinished=4)
except botmod.Stuck:
    after = "stuck"
check("and stuck after that", after, "stuck")


def closed_room(failures, there=True):
    """The planned room cannot be entered: (what the map step gets, whether it plans again, whether it counts as closed)."""
    b, rooms = Bot.__new__(Bot), [Room("elite", 0.6, 0.4, 0.9, reachable=True), Room("enemy", 0.5 if there else 0.8, 0.4, 0.9)]
    b.state = NS(route=[{"kind": "enemy", "x": 0.5, "y": 0.4}], route_pos=0, route_map=[], save=lambda: None)
    b.say, b.log, b.move, b.save_shot, b.sync_route = lambda m: None, lambda **k: None, *[lambda *a: None] * 3
    b.frame, b.force_replan, b.route_failures = lambda: None, False, failures
    saved = botmod.read_map, botmod.mapfull, botmod.pause
    botmod.read_map, botmod.mapfull, botmod.pause = lambda img: NS(rooms=rooms), NS(view_offset=lambda *a: 0.0, steps_to=lambda y: 0), lambda s: None
    out = b.walk_route()
    botmod.read_map, botmod.mapfull, botmod.pause = saved
    return out, b.force_replan, b.room_closed


check("a closed room: plan again once, then choose from the screen", [closed_room(0), closed_room(1), closed_room(5)],
      [(False, True, True), (None, False, True), (None, False, True)])


check("a room that was not read is not closed", closed_room(0, there=False), (False, True, False))


def asks_llm(kind, secs, in_fight=False, thought=0.0):
    """Has the LLM been asked what to press after this many seconds on one screen?"""
    b, asked = Bot.__new__(Bot), []
    b.play, b.use_ding, b.dinged, b.unstick_tries, b.unstick_tried = True, False, False, 0, []
    b.name_cache = {1: "Rock"} if in_fight else {}
    b.say, b.log = lambda m: None, lambda **k: None
    b.try_unstick = lambda why: asked.append(why) or True
    b.same_sig, b.same_since = (kind, ()), time.time() - secs
    b.busy_seen = botmod.llm.busy - thought
    b.watch_progress([], 1050, kind)
    return bool(asked)


check("an unknown screen goes to the LLM soon, others later", [asks_llm(*a) for a in (
    ("unknown", 13), ("unknown", 5), ("event", 13), ("event", 91), ("unknown", 13, True), ("unknown", 37, True))],
      [True, False, False, True, False, True])
check("the LLM's thinking time does not count as stuck", [asks_llm("combat", 130, True, 60), asks_llm("combat", 160, True, 60)],
      [False, True])


def asks_idle(kind, secs, thought=0.0):
    """The same, when the screen reads differently each time and no step has worked for this many seconds."""
    b, asked = Bot.__new__(Bot), []
    b.play, b.use_ding, b.dinged, b.unstick_tries, b.unstick_tried, b.name_cache = True, False, False, 0, [], {}
    b.say, b.log = lambda m: None, lambda **k: None
    b.try_unstick = lambda why: asked.append(why) or True
    b.same_sig, b.same_since, b.idle_since = ("before", ()), time.time(), time.time() - secs
    b.busy_seen = botmod.llm.busy - thought
    b.watch_progress([], 1050, kind)
    return bool(asked)


check("text that flickers does not hide a screen where nothing works", [asks_idle(*a) for a in (
    ("card_choice", 91), ("card_choice", 60), ("card_choice", 130, 60), ("combat", 200), ("map", 200), ("unknown", 91))],
      [True, False, False, False, False, True])

# "Choose 2 cards to Remove." (the Amalgamator event), as read on the Mac.
def card_at(x, name):
    return [Line(name, (int(x * 1867) - 40, 295, 80, 24), 1.0), Line("Attack", (int(x * 1867) - 30, 448, 60, 24), 1.0)]


ask2 = Line("Choose 2 cards to Remove.", (830, 1000, 200, 24), 1.0)
grid4 = [l for x in (0.194, 0.341, 0.487, 0.632) for l in card_at(x, "Strike")] + [ask2]
check("cards to add asked for", botmod.many_prompt([Line("Choose 2 Common Cards to Add to Your Deck.", (800, 1000, 250, 24), 1.0)],
                                                  1050)[1:], (2, "add"))
check("two cards asked for", (botmod.many_prompt(grid4, 1050), botmod.many_prompt(
    [Line("Choose a card to Remove.", (830, 1000, 200, 24), 1.0)], 1050)), (("Choose 2 cards to Remove.", 2, "remove"), None))


def choose_two(confirms_needed):
    b, clicks = Bot.__new__(Bot), []
    b.play, b.win, b.use_llm, b.grid_tries = True, None, False, (-1, "", 0)
    b.state = NS(floor=20, deck=Deck.starter(), build="flexible", save=lambda: None)
    b.say, b.log, b.move, b.save_shot = lambda m: None, lambda **k: None, lambda *a: None, lambda *a: None
    b.guard = b.remember_pointer = b.frame = lambda: None
    b.read = lambda img: (grid4 if clicks.count(botmod.CONFIRM) < confirms_needed else [], 1867, 1050)
    real, botmod.inputs = botmod.inputs, NS(click=lambda win, x, y: clicks.append((x, y)))
    real_pause, botmod.pause = botmod.pause, lambda s: None
    try:
        done = b.many_select_step(grid4, 1867, 1050, "Choose 2 cards to Remove.", 2, "remove")
    except botmod.Stuck:
        done = "stuck"
    botmod.inputs, botmod.pause = real, real_pause
    cards = [c for c in clicks if c != botmod.CONFIRM]
    return done, len(cards), len(set(cards)), sum(c.name == "Strike" for c in b.state.deck.cards)


check("two different Strikes, then the check mark", choose_two(1), (True, 2, 2, 3))
check("it does not go away: stop, the cards are not clicked again", choose_two(99), ("stuck", 2, 2, 5))

b6 = Bot.__new__(Bot)
from stsbot.run import Run
b6.state, b6.event_added, b6.say = Run(floor=20), None, lambda m: None
b6.state.save = lambda: None
for _ in range(2):  # clicked twice
    b6.track_event_card("Amalgamator", NS(title="Combine Strikes", text="Remove 2 Strikes. Add Ultimate Strike to your Deck."))
b6.track_event_card("Other", NS(title="Gamble", text="Add a random card to your Deck."))
check("an event's card is tracked once", [c.name for c in b6.state.deck.cards][-1:] + [len(b6.state.deck.cards)],
      ["Ultimate Strike", len(Deck.starter().cards) + 1])
b6.state = Run()
b6.state.save = lambda: None
n6 = len(b6.state.deck.cards)
for _ in range(2):  # one Bash only, however often it is clicked
    b6.track_event_card("Slippery Bridge", NS(title="Overcome", text="Bash is removed from your Deck."))
check("a card an event takes leaves the tracked deck", (len(b6.state.deck.cards) - n6, "Bash" in [c.name for c in b6.state.deck.cards]), (-1, False))
b6.track_event_card("Neow", NS(title="Large Capsule", text="Obtain 2 random Relics. Add an additional Strike and Defend "
                               "to your Deck. | Obtain 2 random Relics. Add an additional Strike and Defend to your Deck."))
check("Large Capsule's Strike and Defend are tracked as cards the deck knows",
      [(c.name, bool(c.text)) for c in b6.state.deck.cards][-2:], [("Strike", True), ("Defend", True)])
b6.state = Run(floor=4)
b6.state.save = lambda: None
b6.track_event_card("Sunken Treasury", NS(title="Second Chest", text="Gain 356 Gold. Receive Greed."))
b6.track_event_card("Other", NS(title="Curse", text="Obtain a random Curse. Gain 60 Gold."))
check("a curse an event gives is tracked", [c.name for c in b6.state.deck.cards][len(Deck.starter().cards):], ["Greed"])
b6.track_event_card("The Legends Were True", NS(title="Nab the Map", text="Receive the Spoils Map."))
check("and so is a Quest card", [(c.name, c.kind) for c in b6.state.deck.cards][-1], ("Spoils Map", "Quest"))
left = []
for act, act_floor, floor in ((1, 0, 1), (1, 0, 16), (2, 18, 18), (2, 18, 20), (2, 18, 33)):
    b6.state = NS(act=act, act_floor=act_floor, floor=floor)
    left.append(b6.rooms_left())
check("rooms left before the boss", left, [15, 0, 14, 12, 0])

from stsbot.status import name_from_tooltip
real_monster, real_is = botmod.cx.monster, botmod.cx.is_monster
botmod.cx.is_monster = lambda n: n in ("Bowlbug (Rock)", "Terror Eel", "Rocket")
botmod.cx.monster = lambda n: n in ("Bowlbug (Rock)", "Bowlbug (Rcck)", "Terror Eel", "Rocket", "(Rock)", "(Rcck)") or None  # close ones too
check("the monster's name among other words", [botmod.known_ending(t.split()) for t in (
    "ttacks any Bowlbug (Rock)", "Bowlbug (Rock) ecomes", "Bowlbug (Rock)", "any Bowlbug (Rcck)", "Some New Thing", "")],
      ["Bowlbug (Rock)"] * 3 + ["Bowlbug (Rcck)", "New Thing", ""])
botmod.cx.monster, botmod.cx.is_monster = real_monster, real_is
check("Plow's text names Strength", name_from_tooltip("Plow When this enemy has taken 150 damage it is stunned and loses all Strength."), "Plow")
check("Vigor is a status", name_from_tooltip("22 Vigor Terror Eel's next Attack deals 6 additional damage."), "Vigor")
check("status tooltips: the title, not a status in the text", [name_from_tooltip(t, ["Reattach"]) for t in (
    "Rupture Whenever you lose HP on your turn, gain 1 Strength.", "Strength Increases attack damage by 3.",
    "Something New At the start of your turn, gain 2 Strength.", "Reattach Revives with 25 HP.",
    "Decimillipede Vulnerable Takes 50% more damage from Attacks.",
    "1x3 Hard to Kill Reduce all damage taken and HP lost by Exoskeleton to 9. 25/25",
    "Weird Thing Apply 1 Weak and 1 Vulnerable to ALL enemies.")],
      ["Rupture", "Strength", None, "Reattach", "Vulnerable", "Hard to Kill", None])
from stsbot.screen import settle_slots
row = [_E(45, 45, 0.49, 0.7), _E(43, 43, 0.59, 0.7), _E(86, 86, 0.81, 0.7)]
row[0].status_slots = [(0.45, 0.72, 2), (0.47, 0.72, 1), (0.52, 0.72, 4)]  # one row, also past the middle
row[1].status_slots = [(0.65, 0.72, 15), (0.68, 0.72, 3)]  # under the left end of the Beetle's wide bar
settle_slots(row)
check("icons go to the enemy whose bar they start under", [[s[2] for s in e.status_slots] for e in row], [[2, 1, 4], [], [15, 3]])

from stsbot.run import Run, TopBar, read_top_bar
bar_of = lambda *words: read_top_bar([Line(t, (int(x * 1867) - 10, 30, 20, 20), 1.0) for t, x in words], 1867, 1050)
check("the floor beside 3 and beside 5 potion slots", [bar_of(("80/80", 0.118), ("278", 0.212), (f, x), ("17", 0.93)).floor
                                                      for f, x in (("5", 0.442), ("16", 0.509))], [5, 16])
run = Run(floor=10)
run.save = lambda: None
floors = []
for f in (14, 14, 57, 14, 15, 16):
    run.see(TopBar(floor=f, deck_count=20))
    floors.append(run.floor)
check("a floor count left behind catches up, a misread does not count", floors, [10, 10, 10, 10, 15, 16])

run.floor, floors = 5, []
for f in (5, 16, 17, 9, 10, 11):
    run.see(TopBar(floor=f, deck_count=20))
    floors.append(run.floor)
check("run 14: 6 and 7 read as 16 and 17", floors, [5, 6, 7, 9, 10, 11])

_real, _real_caps = _llm.ask, _llm.capabilities
_llm.capabilities = lambda model: {"completion", "vision"}  # no Ollama needed
_llm.ask = lambda *a, **k: {"choice": 1, "reason": "proceed"}
what, desc, reason = unstick.ask(np.zeros((1440, 2560, 3), np.uint8), L2, "test", [])
check("the model's numbered choice becomes a click point", (round(what[0], 2), "Proceed" in desc), (0.89, True))
_llm.ask = lambda *a, **k: None
check("no answer: nothing pressed", unstick.ask(np.zeros((1440, 2560, 3), np.uint8), L2, "test", [])[0], None)
_llm.ask, _llm.capabilities = _real, _real_caps

# ---------- the turn ends at once when nothing can be played
def over(hand, energy, cards=1, belt=(), queue=None, incoming=0, hp=60, block=0, turn=3):
    b = Bot.__new__(Bot)
    b.watch, b.belt, b.blocked, b.fight_queue = NS(cards=cards), dict(enumerate(belt)), set(), queue
    foe = _E(50, 50, 0.7, 0.7, incoming, 1, intent_attack=True)
    b.last_fight = _C(hp, 80, 0, 3, 3, turn, [], [foe])
    c = _C(hp, 80, block, energy, 3, turn, [_K(n, cost, 0.5, 0.8) for n, cost in hand], [foe])
    return b.turn_is_over(c)


from stsbot.screen import Card as _K
planned = {"turn": 3, "potions": False}
check("over: an empty hand; only cards too dear", [over([], 1), over([("Bash", 2)], 1), over([("Strike", 1)], 0)], [True] * 3)
check("not over: a card to play, a free one, an unread cost, before the first card",
      [over([("Strike", 1)], 1), over([("Anger", 0)], 0), over([("Whirlwind", None)], 0), over([], 3, cards=0)], [False] * 4)
check("with a potion only as planned without it", [over([], 0, belt=["p"]), over([], 0, belt=["p"], queue=planned),
      over([], 0, belt=["p"], queue={"turn": 3, "potions": True}), over([], 0, belt=["p"], queue={"turn": 2, "potions": False})],
      [False, True, False, False])
check("a potion may be needed to live", [over([], 0, belt=["p"], queue=planned, incoming=n, hp=30, block=b_)
                                         for n, b_ in ((25, 0), (25, 10), (40, 0))], [False, True, False])


def ends(left, *reads):
    """What combat_step does at each look: (energy, cards in hand) as read, after a card that should have left `left`."""
    b, out = Bot.__new__(Bot), []
    b.play, b.left, b.over_doubted, b.relics, b.state = True, left, None, [], NS(deck=NS(cards=[]), ascension=0)
    b.watch, b.name_cache, b.use_llm = botmod.TurnWatch(), {}, False
    b.watch.turn, b.watch.cards = 3, 2
    b.nobody_there, b.turn_is_over, b.say, b.log = lambda c: False, lambda c: True, lambda m: None, lambda **k: None
    b.end_turn = lambda c: out.append("end")

    def long_way(*a):
        out.append("think")
        raise StopIteration
    b.enrich = long_way
    real = botmod.read_combat
    for energy, cards in reads:
        botmod.read_combat = lambda *a: _C(60, 80, 0, energy, 3, 3, [_K("Bash", 2, 0.5, 0.8) for _ in range(cards)], [_E(50, 50, 0.7, 0.7)])
        n = len(out)
        try:
            b.combat_step(None, [], 1920, 1080)
        except StopIteration:
            pass
        if len(out) == n:
            out.append("look again")
    botmod.read_combat = real
    return out


check("the energy fits what the last card left: over", ends((3, 0, 1), (0, 1)), ["end"])
check("3 read as 0: look again, and end only if the fresh read fits", ends((3, 3, 1), (0, 1), (0, 1)), ["look again", "think"])
check("a card not read, then read", ends((3, 0, 1), (0, 0), (0, 1)), ["look again", "end"])
check("what the last card cost is not known", ends((3, None, 1), (0, 1), (0, 1)), ["look again", "think"])


# ---------- the bot's own damage numbers are not taken for intents
def popups(digits, red=(), seen=(0.70, 0.40), attack=True, above=()):
    """What is left of the digits, and the enemy's attack. red: heights of numbers with a red icon."""
    b = Bot.__new__(Bot)
    b.intent_cache, b.watch = {}, NS(above=list(above), stunned={})
    b.intent_seen = {(2, 0.7): (seen, attack, 12, 2)} if seen else {}
    foe = _E(30, 50, 0.7, 0.7)
    botmod.red_icon = lambda img, x, y: y in red
    left = list(digits)
    b.drop_popups(None, _C(60, 80, 0, 3, 3, 2, [], [foe]), left)
    botmod.red_icon = real_red
    assign_intents([foe], left)
    return [d[0] for d in left], foe.intent_damage * foe.intent_hits


from stsbot.screen import assign_intents
intent, popup = ("12x2", 0.70, 0.40), ("9", 0.72, 0.55)
check("the intent and a pop-up", popups([intent, popup]), (["12x2"], 24))
check("the intent hidden behind it: what was read before counts", popups([popup]), ([], 24))
check("no attack known: a small number goes, one that may stand beside a shield stays to be checked",
      [popups([("3", 0.72, 0.55)], attack=False), popups([popup], attack=False)], [([], 0), (["9"], 9)])
check("a red icon beside it: looked at as before", popups([popup], red=(0.55,)), (["9"], 9))
check("nothing known, or an enemy that can be stunned: as before",
      [popups([popup], seen=None), popups([popup], above=[(0.7, 50)])], [(["9"], 9)] * 2)
check("a number that changed in its place stays", popups([("8x2", 0.705, 0.41)]), (["8x2"], 16))
check("the intents' part of the screen", [round(v, 3) for v in botmod.intents_region([_E(1, 1, 0.55, 0.7), _E(1, 1, 0.95, 0.68)])],
      [0.43, 1, 0.12, 0.665])

# ---------- status icons that look the same are read once
b7, reads = Bot.__new__(Bot), []
b7.strips, b7.crop_read = {}, lambda *a: reads.append(1) or [("5", 0.2, 0.74)]
pic = np.full((1080, 1920, 3), 60, np.uint8)
changed = pic.copy()
changed[800:806, 380:383] = 230  # one stroke of a digit
for p in (pic, pic + 20, pic, changed, changed):
    b7.read_strip(p, 0.2)
check("status icons are read again only when a number changed", len(reads), 2)

check("a big enemy's icons start far left of its middle; beside another enemy nothing is read there",
      [botmod.far_left(0.764, o) and round(botmod.far_left(0.764, o)[0], 3) for o in ([0.25], [0.25, 0.55], [0.25, 0.9], [])],
      [0.584, None, 0.584, None])
b7.strips = {}
b7.crop_read = lambda img, x0, *a: [("21", 0.62, 0.74), ("9", 0.668, 0.74), ("7", 0.59, 0.74)] if x0 < 0.6 else [("2", 0.67, 0.74)]
check("both crops together: no number twice, none from outside the bar", b7.read_strip(pic, 0.764, [0.25]),
      [("21", 0.62, 0.74), ("2", 0.67, 0.74)])

# ---------- an icon taken for a power that this enemy cannot have (run 23: Hardened Shell read as Minion)
def named(tooltip, looks="Minion", own=("Hardened Shell",), other=None, given=(), n=20, looks_taken=2):
    """The statuses of a lone enemy after two looks at its one icon, and how often it was hovered."""
    b, hovers = Bot.__new__(Bot), []
    b.play, b.intent_read, b.slot_cache, b.told_powers, b.shell_seen = True, None, {}, set(), None
    b.name_cache, b.say, b.move, b.crop_read = {(0.7, 75): "X"}, lambda m: None, lambda *a: None, lambda *a: []
    b.whole_row = lambda *a: None
    b.intent_details = lambda *a: False
    b.read_strip = lambda img, x, others=(): [(str(n), 0.68, 0.74)] if x == 0.7 else []
    b.foresight = NS(gained=lambda *a: list(given))
    b.watch = NS(for_good=lambda *a: False)
    b.tooltip = lambda *a: hovers.append(1) or tooltip
    learnt = []
    b.statuses = NS(identify=lambda img, x, y, but=(): next((k for k in [*learnt, looks, other] if k and k not in but), None),
                    is_unknown=lambda *a: not tooltip and bool(hovers), learn=lambda k, *a: learnt.append(k), mark_unknown=lambda *a: None)
    m = {"name": "X", "starting_powers": [{"power": p, "amount": 20} for p in own], "moves": []}
    saved = {k: getattr(botmod.cx, k) for k in ("monster", "available", "starting_powers", "power_names")}
    botmod.cx.monster, botmod.cx.available = lambda name: m, lambda: True
    botmod.cx.starting_powers, botmod.cx.power_names = lambda: frozenset(("Minion", "Hardened Shell")), lambda: ("Minion", "Hardened Shell")
    try:
        for _ in range(looks_taken):
            c = _C(50, 80, 0, 3, 3, 2, [], [_E(75, 75, 0.7, 0.7)])
            b.enrich(np.zeros((90, 160, 3), dtype=np.uint8), c)
    finally:
        for k, v in saved.items():
            setattr(botmod.cx, k, v)
    return c.enemies[0].statuses, len(hovers)


check("the icon's own picture is taken instead", named("", other="Hardened Shell"), ({"Hardened Shell": 20}, 0))
check("else it is hovered, once", named("Hardened Shell Can only lose 20 more HP this turn."), ({"Hardened Shell": 20}, 1))
check("no tooltip: the enemy's own power", named("", n=7), ({"Hardened Shell": 7}, 2))
check("no tooltip and a power of the player's cards: unknown", named("", looks="Demon Form", own=(), n=1)[0], {"?": 1})
check("its last move gave it one", named("", looks="Demon Form", own=(), n=1, given=[("Intangible", 2)])[0], {"Intangible": 1})
check("nor do enemies have Dexterity (Soul Fysh, 2026-12-29)", named("", looks="Dexterity", own=(), n=1, given=[("Intangible", 2)])[0], {"Intangible": 1})
check("the tooltip says it is one all the same", named("Minion Leaves with its leader.", own=(), n=1), ({"Minion": 1}, 1))
check("nothing in question: no hover", named("", looks="Minion", own=("Minion",), n=1), ({"Minion": 1}, 0))

big = cv2.GaussianBlur(np.random.default_rng(2).integers(0, 255, (1440, 2560, 3), dtype=np.uint8), (0, 0), 4)
book = StatusBook()
book.icons = {"Hardened Shell": [status._crop(big, 0.5, 0.7, status.HALF_W, status.HALF_H)]}
small = cv2.resize(big, (1867, 1050), interpolation=cv2.INTER_AREA)
check("a picture saved in a larger window matches in this one",
      [book.identify(p, 0.5 - status.ICON_DX, 0.7 - status.ICON_DY) for p in (big, small)], ["Hardened Shell"] * 2)
check("elsewhere it does not", book.identify(small, 0.3, 0.7), None)

# ---------- the player's long row of icons (the Queen, run 20: a low bar and about 8 icons, 3 of them read)
b8, regions = Bot.__new__(Bot), []
b8.strips, b8.watch = {}, botmod.TurnWatch()
ROW = [(str(n), 0.211 + 0.0225 * k, 0.77) for k, n in enumerate((7, 7, 1, 3, 2, 98, 98, 98))]
b8.crop_read = lambda img, *a: regions.append(a[:4]) or [*ROW, ("5", 0.212, 0.771), ("1", 0.346, 0.79)]


def row_of(n):
    c = _C(60, 80, 0, 3, 3, 2, [], [], 0.25, status_slots=[(x, y, int(t)) for t, x, y in ROW[:n]], player_y=0.733)
    b8.whole_row(pic, c)
    return [s[2] for s in c.status_slots]


check("few icons: nothing more is read", (row_of(3), regions), ([7, 7, 1], []))
check("a row that goes on to the right is read whole", row_of(5), [7, 7, 1, 3, 2, 98, 98, 98])
check("and once icons are missing", row_of(3), [7, 7, 1, 3, 2, 98, 98, 98])
x0, x1, y0, y1 = regions[0]
check("the crop holds the row, but no card costs", (x0 < 0.2, x1 > 0.4, y0 < 0.76, 0.785 < y1 < 0.8, len(regions)), (True, True, True, True, 1))

# ---------- reads begun while the screen is read
import threading
from stsbot.ahead import Ahead


def ahead(on, same=True, fails=False):
    """The regions read, in which thread, and what a look at the enemies gets."""
    b, seen, busy = Bot.__new__(Bot), [], threading.Event()

    def read(crop, scale=1.0):
        seen.append((crop.shape[1], scale, threading.current_thread() is threading.main_thread()))
        busy.set()
        if fails and threading.current_thread() is not threading.main_thread():
            raise RuntimeError("no")
        return [Line("12", (0, 0, 10, 10), 1.0)]
    b.ocr, b.ahead = NS(read=read), None
    (botmod.ideas.off.discard if on else botmod.ideas.off.add)("ahead")
    first = np.zeros((1080, 1920, 3), np.uint8)
    c = _C(60, 80, 0, 3, 3, 2, [], [_E(50, 50, 0.7, 0.7)])
    c.player_x = 0.26
    b.read_ahead(first, c, True)
    if on:
        busy.wait(5)
    got = b.crop_read(first if same else first.copy(), *botmod.intents_region(c.enemies), 2.0)
    botmod.ideas.off.add("ahead")
    if b.ahead:
        b.ahead.worker.shutdown()
    return [t for t, _, _ in got], [m for w, s, m in seen if s == 2.0]


check("off: read when needed", ahead(False), (["12"], [True]))
check("on: read once, in the second thread", ahead(True), (["12"], [False]))
check("another picture is read itself", ahead(True, same=False), (["12"], [False, True]))
check("a read that failed is done again", ahead(True, fails=True), (["12"], [False, True]))
check("it is off until it was measured", botmod.ideas.on("ahead"), False)

# ---------- the pointer is not moved to where it is
b8, moves = Bot.__new__(Bot), []
b8.win, b8.guard, b8.pointer, b8.remember_pointer = botmod.GameWindow(1, "g", 0, 0, 1920, 1080), lambda: None, lambda: (960, 324), lambda: None
real_inputs, botmod.inputs = botmod.inputs, NS(move=lambda win, x, y: moves.append((x, y)))
b8.move(0.5, 0.3)
b8.move(0.5, 0.9)
botmod.inputs = real_inputs
check("the pointer moves only when it has to", moves, [(0.5, 0.9)])

# ---------- numbers: none read twice
from stsbot import ocr as ocrmod
from stsbot.ocr import Ocr
o, asked = Ocr("onnx"), []


class Rec:
    rec_image_shape, rec_batch_num = [3, 48, 320], 6

    def __call__(self, args):
        asked.append((len(args.img), self.rec_image_shape[2]))
        return NS(txts=[str(int(c[0, 0, 0])) for c in args.img], scores=[1.0] * len(args.img))


rec = Rec()
o._ocr = NS(_load_rec_model=lambda: rec)
real_mod = sys.modules.get("rapidocr.ch_ppocr_rec.typings")
sys.modules["rapidocr.ch_ppocr_rec.typings"] = NS(TextRecInput=lambda img, return_word_box: NS(img=img))
crops = [np.full((28, 22, 3), n, np.uint8) for n in (1, 2, 1)]
first, second = o._recognize(crops), o._recognize(crops + [np.full((28, 22, 3), 7, np.uint8)])
check("each crop's own answer", ([t for t, _ in first], [t for t, _ in second]), (["1", "2", "1"], ["1", "2", "1", "7"]))
check("the same pixels are not read twice, and the model's width stays", asked, [(2, 320), (1, 320)])

many, wrong, real_known = [np.full((8, 8, 3), n, np.uint8) for n in range(60)], [], ocrmod.KNOWN_CROPS
ocrmod.KNOWN_CROPS = 20  # so that each call also throws old ones away


def hammer(first):
    try:
        for i in range(300):
            part = [many[(first + i + k) % 60] for k in range(15)]
            if [t for t, _ in o._recognize(part)] != [str(int(c[0, 0, 0])) for c in part]:
                wrong.append("mixed up")
    except Exception as e:  # noqa: BLE001
        wrong.append(repr(e))


every, _ = sys.getswitchinterval(), sys.setswitchinterval(1e-6)
crowd = [threading.Thread(target=hammer, args=(n,)) for n in (0, 20, 40)]
for t in crowd:
    t.start()
for t in crowd:
    t.join()
sys.setswitchinterval(every)
check("several threads at once: every crop gets its own answer", (wrong, len(o._known)), ([], 20))
ocrmod.KNOWN_CROPS = real_known
if real_mod is None:
    del sys.modules["rapidocr.ch_ppocr_rec.typings"]
else:
    sys.modules["rapidocr.ch_ppocr_rec.typings"] = real_mod

# ---------- how much of a decision is reading and how much waiting
from stsbot.pause import pause as real_pause
b9, o9 = Bot.__new__(Bot), Ocr("onnx")
naps = []  # how long each read really took: macOS can stretch a sleep to three times its length


def nap(image, scale):
    t = time.perf_counter()
    time.sleep(0.05)
    naps.append(time.perf_counter() - t)
    return []


o9._read = nap
b9.ocr, b9.times, b9.split = o9, {}, {}
b9.lap_from = o9.spent, o9.reads, botmod.waits.waited
o9.read(None)
o9.read(None)
real_pause(0.03)
b9.lap("details", 0.2)
other = threading.Thread(target=o9.read, args=(None,))
other.start()
other.join()
b9.lap("think", 0.1)
reading, count, waiting = b9.split["details"]
check("the split of a decision's time", (-0.01 <= reading - sum(naps[:2]) < 0.05, count, 0.03 <= waiting < 0.1, b9.times), (True, 2, True, {"details": 0.2, "think": 0.1}))
check("a read in another thread holds nobody up, and each part starts from zero", b9.split["think"], [0.0, 0, 0.0])

# A card that may change the enemies' numbers costs a new look at them, others do not.
def again(kind, text, target=None, **statuses):
    foe = NS(hp=50, statuses={k.replace("_", " "): v for k, v in statuses.items()})
    return botmod.changes_intents(NS(enemies=[foe]), botmod.effects_for("X", text, kind), target)


check("Tainted: a Skill against Vital Spark, and only that", [
    again("Skill", "Gain 5 Block.", Vital_Spark=2), again("Attack", "Deal 6 damage.", 0, Vital_Spark=2), again("Skill", "Gain 5 Block.")],
    [True, False, False])
check("Weak, turning around, a text not understood", [
    again("Attack", "Deal 6 damage. Apply 1 Weak.", 0), again("Attack", "Deal 6 damage.", 0, Back_Attack=1),
    again("Skill", "Gain 5 Block.", Back_Attack=1), again("Skill", "?")], [True, True, False, True])

# The deck count was never read on the map (all of December 2026): enlarged, twice, once per floor
def deck_counts(*looks):
    b, given = Bot.__new__(Bot), [t for look in looks for t in look]
    b.state = Run(floor=9)
    b.crop_read = lambda *a: [(given.pop(0), 0.939, 0.057)]
    return [b.count_deck(None) for _ in looks] + [len(given)]


check("the deck count: two sizes agree", deck_counts(("24", "24"), ("24", "24")), [24, None, 2])
check("they do not: one more look, then the next floor", deck_counts(("24", "4"), ("24", "24"), ("24", "24")), [None, 24, None, 2])

from types import SimpleNamespace as _NS
from stsbot.campfire import GridCard
def synced(names, count, times=1, stale=False):
    b, says, keys = Bot.__new__(Bot), [], []
    b.state = Run(floor=9, deck_stale=stale)
    b.state.save = lambda: None
    b.win, b.say, b.log = None, says.append, lambda **k: None
    b.guard = b.remember_pointer = lambda: None
    b.move = lambda *a: None
    b.read_grid_pages = lambda **k: [[GridCard(n, "Attack", "", 0.1 * i, 0.4) for i, n in enumerate(names)]]
    keep = botmod.inputs, botmod.pause
    botmod.inputs, botmod.pause = _NS(click=lambda *a: None, key=lambda *a: keys.append(a[1])), lambda s: None
    try:
        got = [b.sync_deck(count) for _ in range(times)]
    finally:
        botmod.inputs, botmod.pause = keep
    return got, len(b.state.deck.cards), len(keys), says


start = [c.name for c in Deck.starter().cards]
got = synced(start + ["Headbutt"], len(start) + 1)
check("the deck view adds what was not tracked", (got[0], got[1], "new: Headbutt; gone: none" in got[3][-1]), ([True], len(start) + 1, True))
check("a view that does not settle it is opened twice at most", synced(start, len(start) + 2, 4)[:3], ([False] * 4, len(start), 2))
other = ["Offering"] * len(start)  # Pandora's Box: as many cards, but other ones
check("transformed cards are read though the count fits", [
    "gone: " + ", ".join(start[:1]) in synced(other, len(start), 1, stale)[3][-1] if stale else synced(other, len(start))[2]
    for stale in (True, False)], [True, 0])
check("a name that was not read leaves the deck as it is", synced(start + ["Unknown card"], len(start) + 1)[:2], ([False], len(start)))

# The "+" of a name lies under the next card, but the name is green (measured by the live log, 2026-12-29)
from stsbot.screen import Card as _Card, Combat as _Combat
img = np.zeros((1050, 1867, 3), np.uint8)
for x, colour in ((0.3, (40, 235, 40)), (0.5, (245, 245, 245)), (0.7, (40, 235, 40))):  # thin strokes, about a tenth of the place
    for k in range(-20, 21, 4):
        img[int(0.82 * 1050) - 8:int(0.82 * 1050) + 8, int(x * 1867) + 2 * k] = colour
        img[int(0.82 * 1050) - 8:int(0.82 * 1050) + 8, int(x * 1867) + 2 * k + 1] = colour
c = _Combat(60, 80, 0, 3, 3, 1, [_Card(n, 1, x, 0.82) for n, x in (("Bash", 0.3), ("Strike", 0.5), ("Inflame+", 0.7))], [])
b = Bot.__new__(Bot)
b.name_upgrades(c, img)
check("an upgraded card whose + is hidden is known by its green name", [x.name for x in c.hand], ["Bash+", "Strike", "Inflame+"])
b.name_upgrades(c, None)
check("without a picture nothing changes", [x.name for x in c.hand], ["Bash+", "Strike", "Inflame+"])

# Enthralled has to be played before any other card (2026-12-29, floor 35: four turns of clicking on cards the game did not take)
from stsbot.cards import Effects as _Effects
def enthralled(energy, cost, *names):
    c = _Combat(60, 80, 0, energy, 4, 1, [_Card(n, cost if n == "Enthralled" else 1, 0.3, 0.82, _Effects(known=True)) for n in names], [])
    return botmod.must_first(c), [h.effects.unplayable for h in c.hand]
check("Enthralled goes first", enthralled(4, 2, "Strike", "Enthralled", "Defend"), (1, [False] * 3))
check("also where its cost was not read", enthralled(2, None, "Strike", "Enthralled")[0], 1)
check("too little energy for it: nothing can be played", enthralled(1, 2, "Strike", "Enthralled"), (None, [True] * 2))
check("without it nothing changes", enthralled(1, 2, "Strike", "Defend"), (None, [False] * 2))

# Another card's text lay over Anger, which then seemed to need no target (floor 31, 2026-12-29)
real = botmod.cx.available, botmod.cx.card, botmod.cx.proper_name
botmod.cx.available, botmod.cx.proper_name = lambda: True, lambda n: n
botmod.cx.card = lambda n: {"type": "attack", "text": "Deal 6 damage. Add a copy of this card into your Discard Pile."}
check("another card's text is not taken for its own", [botmod.other_cards_text("Anger", *read) is not None for read in (
    ("Power", "0 Anger Whenever a Exhaust draw 1 c"), ("Attack", "Deal 9 damage. Add a copy of this card into your Discard Pile."),
    ("Attack", "Deal 9 dam age. Add a copy of this card into your Discard Pile."), ("", ""))], [True, False, False, False])
check("but Mad Science comes in several forms", botmod.other_cards_text("Mad Science", "Skill", "Gain 6 Block. Gain"), None)
botmod.cx.available, botmod.cx.card, botmod.cx.proper_name = real

# Lizard Tail was used up on turn 11 of the act 1 boss and counted on until the run ended (2026-12-29)
def back(hp, block, coming, now, turn=5):
    foe = _E(100, 190, 0.7, 0.7, coming, 1)
    return botmod.came_back(_Combat(hp, 87, block, 0, 3, 4, [], [foe]), (4, hp, block, 0, [100]), _Combat(now, 87, 0, 3, 3, turn, [], [foe]))
check("died and came back", [back(1, 5, 20, 36), back(40, 0, 50, 43), back(40, 0, 20, 20), back(30, 0, 0, 33), back(10, 20, 25, 5),
      back(1, 5, 20, 36, turn=9)], [True, True, False, False, False, False])

print(f"test_speed: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
