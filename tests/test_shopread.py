"""Reading the shop and buying, without the game: the text of a real shop screen as it was read, and a stand-in
game that answers the bot's clicks (run: python -m tests.test_shopread)."""

import sys
import tempfile
from pathlib import Path

import numpy as np

from stsbot import bot as botmod
from stsbot import context as cx
from stsbot import run as runmod
from stsbot import shopread as sr
from stsbot.bot import Bot
from stsbot.draft import Deck
from stsbot.ocr import Line
from stsbot.run import Run
from stsbot.screen import screen_kind

passed = failed = 0
W, H = 1867, 1050


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def line(fx, fy, text, width=0.08):
    w = int(width * W)
    return Line(text, (int(fx * W - w / 2), int(fy * H - 10), w, 20), 1.0)


BAR = [(0.118, 0.036, "80/80"), (0.441, 0.036, "5"), (0.826, 0.034, "30:54")]
CARDS = [  # as read on 2026-12-22: x, y of name; label; rows of text
    (0.227, 0.247, "Body Slam", "Attack", [(0.410, "Deal damage equal to your"), (0.424, "Block.")]),
    (0.364, 0.246, "Cinder", "Attack", [(0.409, "Deal 18 damage."), (0.425, "Exhaust 1 card at random.")]),
    (0.500, 0.247, "True Grit", "Skill", [(0.409, "Gain 7 Block."), (0.425, "Exhaust 1 card at random.")]),
    (0.635, 0.246, "Blood Wall", "Skill", [(0.409, "Lose 2 HP."), (0.425, "Gain 16 Block.")]),
    (0.773, 0.245, "Rupture", "Power", [(0.408, "Whenever you lose HP on"), (0.423, "your turn, gain 1 Strength.")]),
    (0.261, 0.592, "Restlessness", "Skill", [(0.740, "Retain."), (0.756, "If your Hand is empty,"), (0.770, "draw 2 cards.")]),
    (0.404, 0.592, "Hidden Gem", "Skill", [(0.749, "A random card without"), (0.778, "gains Replay 2.")]),
]
PRICES = {("card", 0): (0.237, 0.503, 49), ("card", 1): (0.374, 0.504, 50), ("card", 2): (0.510, 0.503, 25),
          ("card", 3): (0.645, 0.504, 48), ("card", 4): (0.783, 0.501, 77), ("card", 5): (0.271, 0.850, 90),
          ("card", 6): (0.414, 0.849, 172), ("relic", 0): (0.525, 0.671, 283), ("relic", 1): (0.602, 0.672, 242),
          ("relic", 2): (0.680, 0.672, 173), ("potion", 0): (0.525, 0.802, 96), ("potion", 1): (0.602, 0.802, 51),
          ("potion", 2): (0.681, 0.802, 48), ("removal", 0): (0.784, 0.823, 75)}


def wares_lines(gold=154, sold=()):
    out = [line(*b) for b in BAR] + [line(0.211, 0.036, str(gold), 0.03)]
    for i, (x, y, name, label, rows) in enumerate(CARDS):
        if ("card", i) not in sold:
            out += [line(x, y, name), line(x, 0.365 if i < 5 else 0.710, label, 0.02)]
            out += [line(x, ry, t) for ry, t in rows]
    return out + [line(x, y, str(p), 0.02) for k, (x, y, p) in PRICES.items() if k not in sold]


# ---------- reading
wares = sr.read_wares(wares_lines(), W, H)
check("all 14 things for sale", len(wares), 14)
check("prices in order", [w.price for w in wares], [49, 50, 25, 48, 77, 90, 172, 283, 242, 173, 96, 51, 48, 75])
check("a card's name, type and text", (wares[2].name, wares[2].card_kind, wares[2].text),
      ("True Grit", "Skill", "Gain 7 Block. Exhaust 1 card at random."))
check("a sold card has no price", len(sr.read_wares(wares_lines(sold=[("card", 2)]), W, H)), 13)
check("a coin read as a letter", sr.read_wares([line(0.237, 0.503, "@49", 0.03)], W, H)[0].price, 49)
check("the wares are recognised", sr.wares_open(wares_lines(), W, H), True)
room = [line(*b) for b in BAR] + [line(0.211, 0.036, "154", 0.03), line(0.894, 0.761, "Proceed")]
check("the room is not the wares", (sr.wares_open(room, W, H), screen_kind(room, W, H)), (False, "proceed"))
check("a card list on top is not the wares", sr.wares_open(wares_lines() + [line(0.5, 0.963, "Choose a card to Remove.")], W, H),
      False)
check("a health bar means a fight", sr.wares_open(wares_lines() + [line(0.6, 0.7, "20/40")], W, H), False)
tip = [line(0.05, 0.10, "Snecko Oil", 0.06), line(0.06, 0.125, "Draw 7 cards. Randomize the", 0.08), line(0.15, 0.2, "172", 0.02)]
check("a tooltip: the name, the text, no stray price", sr.read_tooltip(tip, H), ("Snecko Oil", "Draw 7 cards. Randomize the"))
check("Proceed in the shop's room, and under an event", (sr.in_room(room, W, H), sr.in_room(
    [line(0.689, 0.23, "The Sunken Statue"), line(0.524, 0.596, "Proceed")], W, H)), (True, False))
robe = np.zeros((H, W, 3), np.uint8)
check("no merchant in a dark room", sr.merchant_here(robe), False)
robe[450:800, 1180:1420] = (150, 85, 30)  # the robe's blue (BGR)
check("the merchant's robe", sr.merchant_here(robe), True)


# The Fake Merchant's cloth, run 22 (prices as measured on the picture), with his speech bubble
CLOTH = [(0.524, 0.323, 57), (0.667, 0.388, 44), (0.455, 0.598, 46), (0.597, 0.660, 50), (0.771, 0.582, 57), (0.499, 0.905, 47)]
ON_IT = ["Mango???", "Blood Vial???", "Venerable Tea Set???", "Orichalcum???", "Strike Dummy???", "Lee's Waffle???"]


def cloth(gold=465, sold=()):
    return [line(*b) for b in BAR] + [line(0.211, 0.036, str(gold), 0.03), line(0.7, 0.2, "You haven't seen any sentries around here"),
                                      line(0.56, 0.45, "A S", 0.02)] + [
        line(x, y, str(p), 0.02) for i, (x, y, p) in enumerate(CLOTH) if i not in sold]


check("his six relics and their prices", [(w.kind, w.fake, w.price) for w in sr.read_wares(cloth(), W, H)],
      [("relic", True, p) for _, _, p in CLOTH])
check("his wares are recognised", (sr.wares_open(cloth(), W, H), sr.wares_open(cloth(sold=(0, 1)), W, H)), (True, True))
check("a real shop is not his", any(w.fake for w in wares), False)
check("nor one that is nearly sold out", [w.fake for w in sr.read_wares(
    wares_lines(sold=[k for k in PRICES if k != ("relic", 1)]), W, H)], [False])
check("the name from anywhere in the tooltip", [sr.fake_name([line(0.3, 0.3, t), line(0.3, 0.4, "Poor imitation 47")]) for t in (
    "Orichalcum???", "0richalcum??", "Lees Waffle???", "Something else")], ["Orichalcum???", "Orichalcum???", "Lee's Waffle???", ""])


# ---------- buying: a stand-in game
class Game:
    """Answers clicks as the shop does. `stuck`: clicks on wares do nothing. `popup`: buying opens another screen."""

    def __init__(self, gold=154, stuck=False, wrong_preview=False):
        self.gold, self.stuck, self.wrong_preview = gold, stuck, wrong_preview
        self.screen, self.sold, self.clicks, self.removed = "room", set(), [], []
        self.pointer = sr.PARK

    def lines(self):
        gold = line(0.211, 0.036, str(self.gold), 0.03)
        if self.screen == "room":
            return [line(*b) for b in BAR] + [gold, line(0.894, 0.761, "Proceed")]
        if self.screen == "wares":
            return wares_lines(self.gold, self.sold)
        out = [line(*b) for b in BAR] + [gold, line(0.5, 0.963, "Choose a card to Remove.")]
        for i, n in enumerate(["Strike"] * 5):
            x = 0.195 + 0.146 * i
            out += [line(x, 0.172, n), line(x, 0.318, "Attack", 0.02), line(x, 0.382, "Deal 6 damage.")]
        if self.screen == "preview":
            out += [line(0.5, 0.335, "Bash" if self.wrong_preview else "Strike"), line(0.5, 0.517, "Attack")]
        return out

    def click(self, win, fx, fy):
        self.clicks.append((round(fx, 3), round(fy, 3)))
        at = lambda p: abs(fx - p[0]) < 0.02 and abs(fy - p[1]) < 0.02
        if at(sr.BACK):
            self.screen = {"wares": "room", "list": "wares", "preview": "list"}.get(self.screen, self.screen)
        elif self.screen == "room" and at(sr.MERCHANT):
            self.screen = "wares"
        elif self.screen == "room" and at((0.894, 0.761)):
            self.screen = "map"
        elif self.screen == "wares":
            for (kind, i), (_, _, price) in PRICES.items():
                if at(sr.SLOTS[kind][i][:2]) and (kind, i) not in self.sold and price <= self.gold and not self.stuck:
                    if kind == "removal":
                        self.screen = "list"
                    else:
                        self.gold -= price
                        self.sold.add((kind, i))
        elif self.screen == "list":
            self.screen = "preview"
        elif self.screen == "preview" and at(botmod.CONFIRM):
            self.gold -= 75
            self.sold.add(("removal", 0))
            self.screen = "wares"


tmp = Path(tempfile.mkdtemp())
runmod.RUN_FILE = tmp / "run.json"
botmod.ROOT = tmp
botmod.pause = lambda s: None
TIPS = {("potion", 1): ("Explosive Ampoule", "Deal 10 damage to ALL enemies."), ("potion", 2): ("Fire Potion", "Deal 20 damage."),
        ("potion", 0): ("Snecko Oil", "Draw 7 cards.")}


def visit(game, choose=None, **state):
    """Let the bot go through the shop until it is back in the room and done; returns the bot."""
    b = Bot.__new__(Bot)
    b.play, b.use_llm, b.win, b.relics = True, choose is not None, None, []
    b.shop_floor, b.shop_tries, b.shop_opens, b.last_pointer = -1, (-1, 0), 0, None
    b.relic_end = 0
    b.grid_pick, b.grid_tries = None, (-1, "", 0)
    b.state = Run(floor=5, deck=Deck.starter(), hp=80, max_hp=80, gold=game.gold, **state)
    b.said = []
    b.say, b.log = b.said.append, lambda **k: None
    b.guard = b.remember_pointer = lambda: None
    b.move = lambda fx, fy: None
    b.frame = b.settled_frame = lambda *a: np.zeros((H, W, 3), np.uint8)
    b.read = lambda img: (game.lines(), W, H)
    b.ware_tooltip = lambda w: TIPS.get((w.kind, w.slot), ("", ""))
    botmod.inputs = type("I", (), {"click": game.click, "move": lambda *a: None, "wheel": lambda *a: None})
    if choose:
        botmod.decide_shop = lambda shop, run, notes=(): botmod_choice(choose(shop, run))
    for _ in range(20):
        lines = game.lines()
        kind = "shop" if sr.wares_open(lines, W, H) else screen_kind(lines, W, H)
        if kind == "proceed" and b.shop_floor == 5:
            break
        b.shop_step(kind, b.frame(), lines, W, H)
    b.done = b.shop_floor == 5 and game.screen == "room"
    return b


def botmod_choice(buys):
    from stsbot.brain import ShopChoice
    return ShopChoice(buys, "test", "llm")


def pick(*names):
    """Purchases by name, as decide_shop returns them."""
    from stsbot.shop import wares as all_wares
    return lambda shop, run: [next(b for b in all_wares(shop, run) if b.name == n) for n in names]


g = Game()
b = visit(g, pick("True Grit", "Fire Potion", "Card removal"))
check("three things bought, gold and shop agree", (g.gold, b.state.gold, sorted(k for k, _ in g.sold), b.done),
      (6, 6, ["card", "potion", "removal"], True))
check("the deck: one card in, one Strike out", (sum(c.name == "True Grit" for c in b.state.deck.cards),
                                                sum(c.name == "Strike" for c in b.state.deck.cards)), (1, 4))
g = Game()
real_see, looks = Bot.see_wares, []


def misread(self):
    """The second and third look read a card's name wrongly."""
    wares, gold, img = real_see(self)
    looks.append(1)
    if len(looks) in (2, 3):
        for w in wares:
            w.name = "Tru Gri" if w.name == "True Grit" else w.name
    return wares, gold, img


Bot.see_wares = misread
b = visit(g, pick("True Grit"))
Bot.see_wares = real_see
check("a card misread before the purchase is looked at again", (g.gold < 154, sum(c.name == "True Grit" for c in b.state.deck.cards)), (True, 1))
g = Game()
b = visit(g, pick())
check("nothing to buy: out again", (g.gold, b.done, len(b.state.deck.cards)), (154, True, 10))
g = Game(stuck=True)
b = visit(g, pick("True Grit", "Cinder"))
check("a click that does nothing: stop buying, deck unchanged", (len(b.state.deck.cards), b.done), (10, True))
check("and it is tried once only", sum(c[1] == 0.35 for c in g.clicks), 1)
g = Game(wrong_preview=True)
b = visit(g, pick("Card removal"))
check("the wrong card on the preview is not removed", (g.gold, len(b.state.deck.cards), b.done), (154, 10, True))
g = Game()
b = visit(g)  # no LLM: the rules
check("the rules buy within the gold and leave", (g.gold == b.state.gold, 0 <= g.gold < 154, b.done), (True, True, True))
g = Game()
g.lines = lambda: [line(*x) for x in BAR] + [line(0.211, 0.036, "154", 0.03), line(0.894, 0.761, "Proceed")]
b = visit(g, pick())
check("the wares never open: give up and leave", (b.shop_floor, len(g.clicks) <= 3), (5, True))


class Cloth(Game):
    def lines(self):
        return cloth(self.gold, self.sold) if self.screen == "wares" else super().lines()

    def click(self, win, fx, fy):
        i = next((i for i, (x, y) in enumerate(sr.FAKE_AT) if abs(fx - x) < 0.02 and abs(fy - y) < 0.02), None)
        if self.screen != "wares" or i is None:
            super().click(win, fx, fy)
        elif i not in self.sold:
            self.gold -= CLOTH[i][2]
            self.sold.add(i)


def no_llm(shop, run):
    raise AssertionError("his shop is decided by rules")


real_tips, TIPS = TIPS, {("relic", sr.FAKE + i): (n, sr.FAKES[n]) for i, n in enumerate(ON_IT)}
g = Cloth(gold=465)
b = visit(g, no_llm)
check("two good copies are bought, then out", (b.relics, g.gold, b.state.gold, b.done), (["Orichalcum???", "Strike Dummy???"], 358, 358, True))
g = Cloth(gold=140)
b = visit(g, no_llm)
check("little gold: kept for a real shop", (b.relics, g.gold, b.done), ([], 140, True))
TIPS = {}
g = Cloth(gold=465)
b = visit(g, no_llm)
check("no tooltip could be read: nothing bought, and out", (b.relics, g.gold, b.done), ([], 465, True))
TIPS = real_tips


# ---------- choosing a card on a grid (positions from pictures of the game)
from stsbot.deckview import preview_names, same_card  # noqa: E402

XS = (0.195, 0.341, 0.487, 0.633, 0.778)
KIND = {"Bash": "Attack", "Strike": "Attack", "Spite": "Attack", "Anger": "Attack", "Pommel Strike": "Attack"}


def big(x, name):
    return [line(x, 0.331, name), line(x, 0.513, KIND.get(name.rstrip("+"), "Skill"))]


class Grid:
    """A card grid of three rows, two on screen. Scrolling stops at its ends."""

    def __init__(self, deck, prompt, after="+", slip=0):
        self.deck, self.prompt, self.after, self.slip = deck, prompt, after, slip
        self.top, self.chosen, self.done, self.confirms = 0, None, None, 0
        self.pointer = (0.486, 0.25)

    def lines(self):
        out = [] if self.done else [line(0.5, 0.96, self.prompt)]
        for i, n in enumerate(self.deck[5 * self.top:5 * self.top + 10]):
            x, y = XS[i % 5], 0.172 + 0.349 * (i // 5)
            covered = abs(self.pointer[0] + 0.146 - x) < 0.03 and abs(self.pointer[1] - y - 0.08) < 0.1
            out += [line(x, y, "Until next turn, prevents" if covered else n), line(x, y + 0.146, KIND.get(n.rstrip("+"), "Skill"))]
        if self.chosen:
            if self.after is None:
                out += big(0.5, self.chosen)
            else:
                out += big(0.355, self.chosen) + big(0.647, self.chosen + self.after)
        return out

    def click(self, win, fx, fy):
        self.pointer = (fx, fy)
        if abs(fx - botmod.CONFIRM[0]) < 0.02:
            self.confirms += 1
            self.done = self.chosen
        elif abs(fx - sr.BACK[0]) < 0.02:
            self.chosen = None
        elif not self.chosen:
            col, row = min(range(5), key=lambda i: abs(XS[i] - fx)), round((fy - 0.29) / 0.349)
            i = 5 * (self.top + row - self.slip) + col
            self.slip = 0  # the first click lands a row off
            self.chosen = self.deck[i] if 0 <= i < len(self.deck) else None

    def wheel(self, win, n):
        self.top = min(max(0, (len(self.deck) - 1) // 5 - 1), max(0, self.top + (1 if n < 0 else -1)))


def at_grid(game):
    b = Bot.__new__(Bot)
    b.play, b.use_llm, b.win, b.said = True, False, None, []
    b.grid_pick, b.grid_tries = None, (-1, "", 0)
    b.state = Run(floor=8, deck=Deck.starter(), hp=74, max_hp=80)
    b.say, b.log = b.said.append, lambda **k: None
    b.guard = b.remember_pointer = lambda: None
    b.save_shot = lambda *a: None
    b.move = lambda fx, fy: setattr(game, "pointer", (fx, fy))
    b.frame = b.settled_frame = lambda *a: None
    b.read = lambda img: (game.lines(), W, H)
    botmod.inputs = type("I", (), {"click": game.click, "wheel": game.wheel,
                                   "move": lambda win, x, y: setattr(game, "pointer", (x, y))})
    return b


DECK = ["Defend+", "Defend", "Defend", "Bash+", "Spite", "Pommel Strike", "Taunt", "Anger"]
g = Grid(DECK, "Choose a card to Enchant.", after="")
check("a plain grid is no preview", preview_names(g.lines(), W, H), [])
g.chosen = "Pommel Strike"
check("an enchantment: before and after", preview_names(g.lines(), W, H), ["Pommel Strike"] * 2)
g.after, g.chosen = None, "Strike"
check("a removal: one card", preview_names(g.lines(), W, H), ["Strike"])
check("the same card or not", [same_card(*p) for p in (("Bash+", "Basht"), ("Bash", "Bash+"), ("Strike", "Defend"))],
      [True, False, False])

g = Grid(DECK, "Choose a card to Enchant.", after="")
b = at_grid(g)
b.deck_select_step(None, g.lines(), W, H, g.prompt)
check("a card is chosen, nothing confirmed yet", (g.chosen, g.confirms), ("Defend+", 0))
b.deck_select_step(None, g.lines(), W, H, g.prompt)
check("then it is confirmed once", (g.done, g.confirms), ("Defend+", 1))

# Symbiote: beside the chosen card the game runs through what it may become, mostly unread (stuck, 2026-12-29)
class Changing(Grid):
    def lines(self):
        return [l for l in super().lines() if not (self.chosen and abs(l.center[0] / W - 0.647) < 0.06 and l.center[1] / H < 0.6)]


g = Changing(["Strike", "Defend", "Bash"], "Choose a card to Transform.", after="")
b = at_grid(g)
b.state.save = lambda: None
n = len(b.state.deck.cards)
for _ in range(2):
    b.deck_select_step(None, g.lines(), W, H, g.prompt)
check("a transformation is confirmed by the chosen card alone, which leaves the deck", (g.done, g.confirms, len(b.state.deck.cards) - n),
      ("Strike", 1, -1))

# Dolly's Mirror in a shop, run 5 of 2026-12-22: no big picture of the chosen card, only the check mark.
class Marked(Grid):
    def lines(self):
        big_one, self.chosen = self.chosen, None
        out = super().lines()
        self.chosen = big_one
        return [] if self.done else out


g = Marked(DECK, "Select 1 card to Copy.")
b = at_grid(g)
b.state.save = lambda: None
n = len(b.state.deck.cards)
b.deck_select_step(None, g.lines(), W, H, g.prompt)
check("the marked card is copied, once, and tracked", (g.done, g.confirms, [c.name for c in b.state.deck.cards][n:], b.grid_pick),
      ("Defend+", 1, ["Defend+"], None))

# Gambler's Brew, run 6 of 2026-12-22: "Choose any number of cards to replace." was taken for a turn for an hour.
from types import SimpleNamespace as NS

hand, clicks = ["Strike", "Defend", "Spore Mind", "Bash", "Strike"], []


def hand_click(win, x, y):
    if abs(x - botmod.CONFIRM[0]) < 0.02:
        clicks.append("check mark")
    else:
        clicks.append(hand.pop(round((x - 0.3) / 0.1)))


b = at_grid(Grid([], ""))
b.prompt_tries = 0
b.read = lambda img: (None, W, H)
real_read, real_card, real_inputs = botmod.read_combat, botmod.cx.card, botmod.inputs
botmod.read_combat = lambda *a: NS(hand=[NS(name=n, x=0.3 + 0.1 * i, y=0.82) for i, n in enumerate(hand)])
botmod.cx.card = lambda n: {"type": "Curse"} if n == "Spore Mind" else {"type": "Attack"}
botmod.inputs = NS(click=hand_click)
while "check mark" not in clicks:
    b.any_number_step(None, None, W, H)
botmod.read_combat, botmod.cx.card, botmod.inputs = real_read, real_card, real_inputs
check("curses and Strikes are replaced one by one, then the check mark", (clicks, hand),
      (["Strike", "Spore Mind", "Strike", "check mark"], ["Defend", "Bash"]))
check("the prompt", bool(botmod.ANY_NUMBER.search("Choose any number of cards to replace.")), True)

UP = ["Strike"] * 4 + ["Defend"] * 4 + ["Spite", "Pommel Strike", "Taunt", "Anger"]
for slip, name in ((0, "straight away"), (1, "after a click that hit the row above")):
    g = Grid(UP, "Choose a card to Upgrade.", slip=slip)
    b = at_grid(g)
    ok = b.choose_on_grid("Taunt", "upgrade")
    check(f"Taunt is chosen {name}", (ok, g.chosen, g.confirms), (True, "Taunt", 0))
g = Grid(UP, "Choose a card to Upgrade.")
g.top = 1
b = at_grid(g)
check("scrolls up to a card on the first page", (b.choose_on_grid("Strike", "upgrade"), g.top), (True, 0))
g = Grid(UP, "Choose a card to Upgrade.")
b = at_grid(g)
b.upgrade_step(None, g.lines(), W, H)
check("the card upgraded in the game is the one recorded",
      [c.name for c in b.state.deck.cards if c.name.endswith("+")], [g.done + "+"])

# ---------- the relic bar
real_relic_in = cx.relic_in
cx.relic_in = lambda text: next(({"name": n} for n in ("Burning Blood", "Vajra", "Sai") if text.startswith(n)), None)
bar, hovered = [], []


def bar_tooltip(x, y, region):
    k = round((x - botmod.RELIC_X0) / botmod.RELIC_DX)
    hovered.append(k)
    return bar[k] if k < len(bar) else ""


b = Bot.__new__(Bot)
b.relics, b.relic_slots, b.relic_end = [], -1, 0
b.tooltip, b.move, b.say, b.log = bar_tooltip, lambda *a: None, lambda m: None, lambda **k: None
ROCK = "Odd Rock Gain one gold every turn."
bright = np.full((720, 1280, 3), 200, np.uint8)  # the map behind the bar: every place looks filled
bar[:] = ["Burning Blood Heal 6 HP.", ROCK, "Vajra Gain 1 Strength.", "B", "3 Legend", "Unknown"]
b.read_relics(bright)
check("scraps of the map are no relics, an unknown relic is", b.relics, ["Burning Blood", ROCK, "Vajra"])
check("two empty places end the bar", hovered, [0, 1, 2, 3, 4])
hovered.clear()
b.read_relics(bright)
check("nothing new: one look at the next place", (hovered, len(b.relics)), ([3], 3))
bar[3] = "Sai Gain 7 Block."
b.read_relics(bright)
check("a new relic on a bright map is found", b.relics, ["Burning Blood", ROCK, "Vajra", "Sai"])
dark = bright.copy()
dark[:, int(1280 * (botmod.RELIC_X0 + 3.5 * botmod.RELIC_DX)):] = 0
b.read_relics(dark)
hovered.clear()
b.read_relics(dark)
check("a dark map: no look at all while the count stays", (hovered, len(b.relics)), ([], 4))
b.relics.append("Lantern")  # bought: known, before its place in the bar is read
b.relic_end += 1
bar[4:5] = ["Lantern Gain 1 Energy.", "x"]
cx.relic_in, lantern = (lambda text, old=cx.relic_in: {"name": "Lantern"} if text.startswith("Lantern") else old(text)), cx.relic_in
b.relic_slots = -1
b.read_relics(bright)
check("run 16: a bought relic counts once", b.relics.count("Lantern"), 1)
b.relic_slots, b.relic_end = botmod.RELIC_MAX, 4
b.read_relics(bright)
check("also when its place is read later", b.relics.count("Lantern"), 1)
cx.relic_in = lantern
bar[4:5] = []
bar[1] = ""
b.relic_slots = -1
b.read_relics(bright)
check("one unread place does not end the bar", b.relics, ["Burning Blood", "Vajra", "Sai"])
bar[:] = ["Burning Blood Heal 6 HP.", "Vajra Gain 1 Strength.", "42 Sai Gain 7 Block."]
used = bright.copy()  # run 9: the second relic is used up and grey, the third shows a counter, then the bar ends
for a, z in ((0.5, 1.5), (2.5, 99)):
    used[:, int(1280 * (botmod.RELIC_X0 + a * botmod.RELIC_DX)):int(1280 * (botmod.RELIC_X0 + z * botmod.RELIC_DX))] = 0
b.relic_slots = -1
hovered.clear()
b.read_relics(used)
check("relics behind a used-up one are read", (b.relics, hovered), (["Burning Blood", "Vajra", "Sai"], [0, 1, 2]))
cx.relic_in = real_relic_in

print(f"test_shopread: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
