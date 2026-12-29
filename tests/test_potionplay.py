"""Potions in play, without the game or the model: the LLM's plans with potions, and a stand-in game with a belt
(run: python -m tests.test_potionplay)."""

import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from stsbot import ideas, bot as botmod
from stsbot import brain, llm, potions
from stsbot import run as runmod
from stsbot.bot import Bot
from stsbot.brain import PotionStep
from stsbot.cards import effects_for
from stsbot.draft import Deck
from stsbot.ocr import Line
from stsbot.planner import plan_turn, plan_with
from stsbot.potions import belt_slots, belt_visible, filled_slots, make_potion, slot_x
from stsbot.run import Run
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0
W, H = 1920, 1080


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def card(n, cost, text, kind):
    c = Card(n, cost, 0.4, 0.82)
    c.effects = effects_for(n, text, kind)
    return c


def fight(hp=40, foes=((30, 13), (10, 4)), turn=1, energy=3):
    hand = [card("Strike", 1, "Deal 6 damage.", "Attack"), card("Defend", 1, "Gain 5 Block.", "Skill"),
            card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")]
    return Combat(hp, 80, 0, energy, 3, turn, hand,
                  [Enemy(h, 40, 0.65 + 0.2 * i, 0.7, d, 1, intent_attack=bool(d)) for i, (h, d) in enumerate(foes)])


FIRE = ("Fire Potion", "Deal 20 damage.")
BLOCK = ("Block Potion", "Gain 12 Block.")
SWIFT = ("Swift Potion", "Draw 3 cards.")
POWER = ("Power Potion", "Choose 1 of 3 random Power cards to add into your Hand. It's free to play this turn.")

# ---------- the LLM's plans
answers, prompts = [], []


def fake_ask(system, user, model=None, kind="", careful=False, quick=False):
    llm.last.update(seconds=0.0, error="", raw="")
    prompts.append((system, user))
    return answers.pop(0) if answers else None


llm.ask = fake_ask
ideas.off |= {"quickeasy", "quick"}  # the questions here are thought about


def ask(*replies, held=(FIRE, BLOCK), reason="elite", nudge=False, c=None):
    c = c or fight()
    opts = []
    best = plan_turn(c, opts)
    answers[:], prompts[:] = list(replies), []
    return brain.decide_fight(c, opts, [], [], best, potions=[make_potion(i, *p) for i, p in enumerate(held)],
                              reason=reason, slots=3, nudge=nudge)


ch = ask({"plan": [{"potion": "Fire Potion", "target": 1}, {"card": "Bash", "target": 1}, {"potion": "Block Potion"}]})
check("a potion first, cards and a potion after it", (ch.action, ch.potion, ch.rest),
      (None, PotionStep("Fire Potion", 0), [("Bash", 0), PotionStep("Block Potion", None)]))
check("the prompt names each potion, its effect and why", all(
    t in prompts[0][1] for t in ("Fire Potion: Deal 20 damage.", "Block Potion: Gain 12 Block.", "ELITE", "2 held, 3 slots")), True)
check("and says what the simulator makes of it", "simulator's best turn with it" in prompts[0][1], True)
ch = ask({"plan": [{"card": "Fire Potion", "target": 9}]})
check("a potion written as a card counts; a bad target becomes the weakest enemy", ch.potion, PotionStep("Fire Potion", 1))
ch = ask({"plan": [{"potion": "Elixir"}]}, {"plan": [{"card": "Strike", "target": 1}]})
check("a potion not held is asked again", (ch.potion, ch.action.card), (None, 0))
ch = ask({"plan": [{"potion": "Elixir"}, {"card": "Strike", "target": 1}]})
check("or left out when cards follow", (ch.action.card, len(prompts)), (0, 1))
ch = ask({"plan": [{"card": "Strike", "target": 1}]}, {"plan": [{"potion": "Block Potion"}, {"card": "Strike"}]}, nudge=True)
check("a plan without potions is asked about them once", ch.potion, PotionStep("Block Potion", None))
ch = ask({"plan": [{"card": "Strike", "target": 1}]}, {"plan": [{"card": "Bash", "target": 1}]}, {"plan": []}, nudge=True)
check("holding them twice stands", (ch.potion, ch.action.card, len(prompts)), (None, 2, 2))
ch = ask({"plan": [{"card": "Strike", "target": 1}]}, None, nudge=True)
check("no second answer: the first plan stands", (ch.source, ch.action.card), ("llm", 0))
ch = ask({"plan": [{"card": "Strike", "target": 1}]}, held=(), nudge=True)
check("no potions: no word about them, one question",
      (len(prompts), "Potions (" in prompts[0][1], prompts[0][0] == brain.FIGHT_SYSTEM), (1, False, True))

c = fight(foes=((20, 13),), energy=0)
c2, p = plan_with(c, "Fire Potion", make_potion(0, *FIRE).effects)
check("the simulator can add a potion: the kill costs no HP", p.why, "deal 20, kill 1, take 0 of 0")
c = fight(foes=((30, 0),), energy=0)
c.enemies[0].statuses["Vulnerable"] = 2
check("Vulnerable does not raise a potion's damage", "deal 20," in plan_with(c, "Fire Potion", make_potion(0, *FIRE).effects)[1].why, True)

new, held = make_potion(-1, *FIRE), [make_potion(0, *SWIFT), make_potion(1, *BLOCK)]
answers[:] = [{"throw_out": "Swift Potion", "reason": "weaker"}]
check("swap: the LLM's choice", brain.decide_swap(new, held, 50, 80, 7, "flexible", None)[0], 0)
answers[:] = [{"throw_out": "none", "reason": "equal"}]
check("swap: none keeps the belt", brain.decide_swap(new, held, 50, 80, 7, "flexible", 0)[0], None)
check("swap: no answer, the rules", brain.decide_swap(new, held, 50, 80, 7, "flexible", 1)[::2], (1, "rules"))


# ---------- a stand-in game
class Game:
    """A top bar with a belt, its tooltips and menus, and what clicks do to them."""

    def __init__(self, held, slots=3, stubborn=False, reward=None, choice=()):
        self.belt = {i: p for i, p in enumerate(held)}
        self.slots, self.stubborn, self.reward, self.choice = slots, stubborn, reward, list(choice)
        self.covered = False
        self.menu = self.aiming = None
        self.pointer, self.log, self.hovers = (0.5, 0.5), [], 0

    def frame(self):
        img = np.full((H, W, 3), (79, 68, 44), np.uint8)
        x0, x1 = 0.2596, slot_x(self.slots - 1) + 0.019
        img[int(0.008 * H):int(0.063 * H), int(x0 * W):int(x1 * W)] = (37, 31, 19)
        for i in range(self.slots):
            cx, cy, r = int(slot_x(i) * W), int(0.0356 * H), int(0.007 * W)
            white = i in self.belt and self.belt[i][0] == "Potion of Binding"
            img[cy - r:cy + r, cx - r:cx + r] = (85, 88, 80) if i not in self.belt else (
                (245, 245, 245) if white else (40, 40, 220))
        return img // 8 if self.covered else img

    def slot_at(self, fx, fy):
        return next((i for i in self.belt if abs(fx - slot_x(i)) < 0.012), None) if fy < 0.07 else None

    def click(self, win, fx, fy, right=False):
        i = self.slot_at(fx, fy)
        if i is not None:
            self.menu = i
        elif self.menu is not None and abs(fx - slot_x(self.menu)) < 0.05 and 0.14 < fy < 0.3:
            name = self.belt[self.menu][0]
            if fy > 0.22:
                self.log.append(("discard", name))
                del self.belt[self.menu]
            elif self.stubborn:
                pass
            elif "damage" in self.belt[self.menu][1]:
                self.aiming = self.menu
            else:
                self.log.append(("drink", name))
                del self.belt[self.menu]
            self.menu = None
        elif self.aiming is not None:
            self.log.append(("throw", self.belt.pop(self.aiming)[0], round(fx, 2)))
            self.aiming = None
        elif self.reward and 0.35 < fy < 0.42:
            if len(self.belt) < self.slots:
                self.belt[next(i for i in range(self.slots) if i not in self.belt)] = self.reward
                self.reward = None
        elif self.choice and 0.3 < fy < 0.6:
            self.log.append(("pick", round(fx, 2)))
            self.choice = []
        else:
            self.log.append(("click", round(fx, 2), round(fy, 2)))


tmp = Path(tempfile.mkdtemp())
runmod.RUN_FILE = tmp / "run.json"
botmod.ROOT = botmod.LOGS = tmp
botmod.pause = lambda s: None
from stsbot import context as cx

cx.available = lambda: False


def make_bot(game, use_llm=False, room=""):
    b = Bot(play=True, resume=False, use_llm=False)
    b.use_llm, b.last_room = use_llm, room
    b.state = Run(floor=7, deck=Deck.starter(), hp=40, max_hp=80)
    b.said, b.logged = [], []
    b.say, b.log = b.said.append, lambda **k: b.logged.append(k)
    b.guard = b.remember_pointer = lambda: None
    b.move = lambda fx, fy: setattr(game, "pointer", (fx, fy))
    b.frame = b.settled_frame = lambda *a, **k: game.frame()
    b.save_shot = lambda *a: None

    def read_potion(i):
        game.hovers += 1
        return make_potion(i, *game.belt[i])

    b.read_potion = read_potion
    b.potion_menu = lambda: {} if game.menu is None else {
        "throw" if "damage" in game.belt[game.menu][1] else "drink": (slot_x(game.menu), 0.176),
        "discard": (slot_x(game.menu), 0.262)}
    b.keys = []
    botmod.inputs = type("I", (), {"click": game.click, "move": lambda *a: None, "key": lambda w, k: b.keys.append(k),
                                   "drag": lambda w, a, d: game.log.append(("drag", round(d[0], 2)))})
    b.enrich = lambda img, c: None
    b.reread_intents = b.recheck_texts = lambda c: None
    b.card_text = lambda c, k: (k.effects.kind, k.effects.text)
    b.enemy_names = lambda c: []
    b.card_was_played = lambda *a: True
    return b


def turn(b, game, c):
    botmod.read_combat = lambda lines, W, H: c
    game.log.clear()
    b.combat_step(game.frame(), [], W, H)
    return list(game.log)


g = Game([FIRE, BLOCK])
check("slots and icons are read from the picture", (belt_slots(g.frame(), 0), filled_slots(g.frame(), 0)), (3, [0, 1]))
check("a relic's extra slot is seen, and A4's missing one",
      (belt_slots(Game([], 4).frame(), 0), belt_slots(Game([FIRE], 2).frame(), 4)), (4, 2))
check("a dark picture: the ascension's number", (belt_slots(np.zeros((H, W, 3), np.uint8), 0)), 3)

white = Game([("Potion of Binding", "Apply 1 Weak and Vulnerable to ALL enemies."), FIRE])
check("a white potion is seen, an empty slot is not one", filled_slots(white.frame(), 0), [0, 1])
check("an empty belt is in view, a covered one is not", (belt_visible(Game([]).frame(), 0),
                                                       belt_visible(white.frame() // 8, 0)), (True, False))

b = make_bot(g)
check("normal fight, room on the belt: a card is played", turn(b, g, fight())[0][0], "drag")
turn(b, g, fight(turn=2))
check("the belt is hovered once per fight", g.hovers, 2)
check("an emergency later in the fight uses one", turn(b, g, fight(hp=5, turn=3, energy=0))[0][0] in ("throw", "drink"), True)
check("without hovering again", g.hovers, 2)
g = Game([FIRE, BLOCK])
b = make_bot(g)
b.fight_belt(g.frame())
g.covered = True
check("a covered belt is not taken for an empty one", (len(b.fight_belt(g.frame())), b.slot_emptied(0), g.hovers), (2, False, 2))
g = Game([])
b = make_bot(g, room="elite")
check("an empty belt: no hover, straight to the cards", (turn(b, g, fight())[0][0], g.hovers), ("drag", 0))

g = Game([FIRE, BLOCK], stubborn=True)
b = make_bot(g, room="elite")
b.use_llm = True
answers[:] = [{"plan": [{"potion": "Block Potion"}, {"card": "Strike", "target": 2}], "reason": "r"}]
turn(b, g, fight())
check("a potion the game does not take is left alone, and the game is not paused",
      (b.belt[1].failed, b.keys, b.fight_queue), (True, [], None))

g = Game([FIRE, BLOCK])
b = make_bot(g, use_llm=True, room="elite")
answers[:] = [{"plan": [{"potion": "Fire Potion", "target": 2}, {"card": "Strike", "target": 1}, {"potion": "Block Potion"}],
               "reason": "r"}]
prompts.clear()
got = [turn(b, g, fight()) for _ in range(2)]
c = fight(energy=2)
c.hand.pop(0)
got.append(turn(b, g, c))
check("elite: potion, card, potion from one question", ([x[0][0] for x in got], got[0][0][1:], len(prompts)),
      (["throw", "drag", "drink"], ("Fire Potion", 0.85), 1))
has = "This turn you already played: Fire Potion -> enemy 2, Strike -> enemy 1, Block Potion."
check("the notes hold what the game took, and are saved", (has in "\n".join(b.state.notes.fight_lines()),
                                                         Run.load().notes.to_json() == b.state.notes.to_json()), (True, True))
answers[:] = [{"plan": [], "reason": "r"}] * 2
for _ in range(2):  # the Strike should have left 1 energy, so the first look is repeated
    turn(b, g, fight(energy=0))
answers[:] = [{"plan": [{"card": "Strike", "target": 1}], "reason": "r"}]
prompts.clear()
turn(b, g, fight(hp=30, turn=2))
check("the next turn's question tells of this one", ("- Turn 1: played Fire Potion" in prompts[0][1],
                                                    "lost 10 HP in the enemy turn" in prompts[0][1]), (True, True))
g = Game([FIRE])
b = make_bot(g, use_llm=True)
answers[:] = [{"plan": [{"card": "Strike", "target": 1}], "reason": "r"}]
prompts.clear()
check("normal fight with room: the LLM is not bothered with potions",
      (turn(b, g, fight())[0][0], "Potions (" in prompts[0][1]), ("drag", False))
answers[:] = [{"plan": [{"card": "Strike", "target": 1}], "reason": "r"}] * 2
check("it would die holding a potion that helps: used anyway", turn(b, g, fight(hp=3, turn=2, energy=0))[0][0], "throw")
g = Game([SWIFT, BLOCK, FIRE])
b = make_bot(g, use_llm=True)
answers[:] = [None]
check("full belt and no answer from the LLM: the rules spend one", turn(b, g, fight())[0][0] in ("throw", "drink"), True)

g = Game([SWIFT, BLOCK, FIRE])
b = make_bot(g, use_llm=True)
quicks = []


def late_ask(system, user, kind="", careful=False, quick=False):
    quicks.append(quick)
    llm.last.update(seconds=1.0 if quick else 60.0, error="" if quick else "no answer: took too long", raw="")
    return {"plan": [{"card": "Strike", "target": 1}], "reason": "r"} if quick else None


llm.ask = late_ask
first = turn(b, g, fight())[0][0]
rec = [r for r in b.logged if r["kind"] == "llm_potion"]
check("out of time, then a potion: the wait is in the log", (first in ("throw", "drink"), [(r["seconds"], r["error"][:9]) for r in rec]),
      (True, [(60.0, "no answer")]))
turn(b, g, fight())
check("the rest of that turn is asked without thinking", (quicks[0], set(quicks[1:])), (False, {True}))
for _ in range(2):  # nothing left to play: the turn ends
    turn(b, g, fight(energy=0))
quicks.clear()
turn(b, g, fight(turn=2))
check("the next turn is thought about again", quicks[0], False)
llm.last.update(seconds=0.0, error="")
llm.ask = fake_ask


# ---------- cards to choose from in a fight
def line(fx, fy, text, w=0.06):
    return Line(text, (int((fx - w / 2) * W), int(fy * H - 10), int(w * W), 20), 1.0)


def choice_screen(title=True):
    out = [line(0.9, 0.82, "End Turn 3")] + ([line(0.5, 0.2, "Choose a Card")] if title else [])
    for x, n in ((0.35, "Inflame"), (0.5, "Barricade"), (0.65, "Rupture")):
        out += [line(x, 0.35, n), line(x, 0.5, "Power", 0.03), line(x, 0.55, "Exhaust a card.")]
    return out


for title in (True, False):
    g = Game([POWER], choice=[1])
    b = make_bot(g, use_llm=True, room="elite")
    answers[:] = [{"plan": [{"potion": "Power Potion"}], "reason": "r"}]
    turn(b, g, fight())
    b.read = lambda img: (choice_screen(title), W, H)
    b.watch_progress = lambda *a: None
    b.crop_read = lambda *a: []
    answers[:] = [{"pick": "Barricade", "reason": "r"}]
    deck = len(b.state.deck.cards)
    b.step()
    check(f"Power Potion (title read: {title}): the LLM's card is picked, for the hand and not the deck",
          (g.log[-1], len(b.state.deck.cards) - deck), (("pick", 0.5), 0))
b.fighting, b.choice_until = False, 0.0
check("outside a fight nothing is taken for that screen", b.fight_choice_lines([line(0.5, 0.2, "Choose a card to Exhaust.")], W, H), None)

# Seeker Strike shows 3 cards too; the bot clicked End Turn over them for two and a half hours (2026-12-29)
b.fighting = True
seeker = Card("Seeker Strike", 1, 0.5, 0.8)
seeker.effects = effects_for("Seeker Strike", "Deal 9 damage. Choose 1 of 3 cards in your Draw Pile to add into your Hand.", "Attack")
two = [l for l in choice_screen(None) if l.center[0] / W < 0.6]  # three are recognized without being announced
shown = [b.fight_choice_lines(two, W, H) is not None]
b.expect_choice(seeker)
shown.append(b.fight_choice_lines(two, W, H) is not None)
check("a card that lets choose: its cards are looked for", shown, [False, True])
b.choice_until = 0.0
check("three cards side by side in a fight need no title (Hellraiser played Seeker Strike)",
      b.fight_choice_lines(choice_screen(None), W, H) is not None, True)
b.fighting = False
check("outside a fight they do", b.fight_choice_lines(choice_screen(None), W, H), None)
b.fighting = True
check("its title at the bottom is enough",
      b.fight_choice_lines(two + [line(0.5, 0.963, "Select a card to put in your Hand.")], W, H) is not None, True)
b.choice_until, b.end_clicks, stuck = 0.0, (None, 0), None
here = fight()
for n in range(1, 9):
    try:
        b.end_turn(here)
    except botmod.Stuck:
        stuck = n
        break
    if n == 2:
        early = b.choice_until
check("a turn that does not end: look for cards to choose, then stuck", (early, b.choice_until > 0, stuck), (0.0, True, botmod.MOST_ENDS + 1))


def ended_then_choice(until, label):
    """The turn the bot thinks it is in, after End Turn, a choice of cards and the next look at the fight."""
    b = make_bot(Game([]), use_llm=False, room="elite")
    b.fighting = True
    first, after = fight(turn=1, energy=0), fight(turn=2, energy=3)
    b.watch.see(first)
    b.end_turn(first)
    b.choice_until = until
    b.choice_tries = 0
    b.fight_card_step(None, choice_screen(True)[1:] + [line(0.9, 0.82, label)], W, H)
    return b.watch.ended is not None and (b.watch.see(after), b.watch.turn)[1]


check("a choice right after a real End Turn belongs to the next turn (Frog Knight, 2026-12-29)",
      (ended_then_choice(0.0, "End Turn"), ended_then_choice(time.time() + 9, "End Turn 2")), (2, 2))
check("one that the bot's own card opened: End Turn went nowhere", ended_then_choice(time.time() + 9, "End Turn 1"), False)


# ---------- a potion reward with a full belt
def loot(game, replies, use_llm=True):
    b = make_bot(game, use_llm)
    b.hover_wait = lambda *a, **k: game.frame()
    b.ocr = type("O", (), {"read": lambda s, img, scale=1.0: [Line(game.reward[0], (20, 40, 90, 20), 1.0),
                                                              Line(game.reward[1], (20, 66, 200, 20), 1.0)]})()
    answers[:] = replies
    for _ in range(8):
        rows = [line(0.5, 0.38, game.reward[0])] if game.reward else []
        b.loot_step(rows, W, H, game.frame())
        if any(x[0] == "click" for x in game.log):
            break
    return b


g = Game([SWIFT, BLOCK, POWER], reward=FIRE)
loot(g, [{"throw_out": "Swift Potion", "reason": "weak"}])
check("a better reward: one thrown out, the new one taken", (g.log[0], sorted(p[0] for p in g.belt.values())),
      (("discard", "Swift Potion"), ["Block Potion", "Fire Potion", "Power Potion"]))
g = Game([FIRE, BLOCK, POWER], reward=SWIFT)
loot(g, [{"throw_out": "none", "reason": "weaker"}])
check("a worse reward: left, nothing thrown out, on we go", (g.log[0][0], g.reward, len(g.belt)), ("click", SWIFT, 3))
g = Game([FIRE], reward=SWIFT)
loot(g, [])
check("room on the belt: just taken", (g.reward, len(g.belt)), (None, 2))

print(f"test_potionplay: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
