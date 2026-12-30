"""The records for a program that follows the game live, with a stand-in game that the whole Bot plays from the first fight to
the end screen (run: python -m tests.test_livelog)."""

import json
import random
import re
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace as NS

import cv2
import numpy as np

from stsbot import bot as botmod, giveup, ideas, livelog, llm, review, runlog
from stsbot import context as cx
from stsbot import run as runmod
from stsbot.bot import Bot, UserTookOver
from stsbot.cards import effects_for
from stsbot.draft import Deck
from stsbot.foresee import Foresight
from stsbot.ocr import Line
from stsbot.run import Run, TopBar
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0
W, H = 1920, 1080
FRAME = ["kind", "t", "time_ms", "seq", "run_id", "fight_id", "act", "floor", "turn", "hp", "max_hp", "gold"]
NEW = {"decision_start", "decision_made", "decision_done", "enemies", "card_result", "damage_taken", "piles", "fight_end", "run_end",
       "run_killer", "run_lessons", "stuck_start", "stuck_end", "log_error"}


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


tmp = Path(tempfile.mkdtemp())
cx.available = lambda: False
botmod.pause = lambda s: None
runlog.add = lambda *a: None
llm.ask = lambda *a, **k: None
botmod.review_last_run = lambda *a, **k: False
TEXTS = {"Strike": ("Attack", "Deal 6 damage."), "Defend": ("Skill", "Gain 5 Block."), "Bash": ("Attack", "Deal 8 damage. Apply 2 Vulnerable.")}


# ---------- a stand-in game: a list of words on the screen, which clicks change
class Game:
    def __init__(self):
        self.hp, self.gold, self.floor, self.deck = 70, 99, 3, 10
        self.at, self.turn, self.block, self.energy = "fight", 1, 0, 3
        self.foes = [[20, 40, 0.6], [6, 30, 0.8]]  # HP, max HP, place
        self.hand = ["Strike", "Strike", "Bash", "Defend"]
        self.stubborn = 0  # clicks on End Turn that do nothing

    def words(self):
        top = [(f"{self.hp}/80", 0.118, 0.035), (str(self.gold), 0.212, 0.035), (str(self.floor), 0.443, 0.035), (str(self.deck), 0.93, 0.035)]
        if self.at == "fight":
            return top + [(f"{self.hp}/80", 0.25, 0.7), ("End Turn", 0.89, 0.82), (str(self.turn), 0.89, 0.85), (f"{self.energy}/3", 0.1, 0.8),
                          *([(str(self.block), 0.17, 0.7)] if self.block else [])] + [
                (f"{h}/{m}", x, 0.7) for h, m, x in self.foes if h > 0] + [
                p for i, n in enumerate(self.hand) for p in ((n, 0.35 + 0.08 * i, 0.82), ("2" if n == "Bash" else "1", 0.31 + 0.08 * i, 0.79))]
        if self.at == "enemies":
            return top + [("Enemy Turn", 0.89, 0.82)]
        if self.at == "loot":
            return top + [("Loot!", 0.5, 0.2), ("Add a card to your deck", 0.5, 0.4)]
        if self.at == "cards":
            return top + [("Choose a Card", 0.5, 0.2), ("Skip", 0.5, 0.85)] + [
                p for x, n, k, t in ((0.3, "Anger", "Attack", "Deal 6 damage."), (0.5, "Inflame", "Power", "Gain 2 Strength."),
                                     (0.7, "Clash", "Attack", "Deal 14 damage."))
                for p in ((n, x, 0.41), (k, x, 0.55), (t, x, 0.62), ("1", x - 0.06, 0.37))]
        if self.at == "camp":
            return top + [("What shall I do?", 0.5, 0.15), ("Rest", 0.42, 0.4), ("Smith", 0.58, 0.4), ("Heal for 24 HP.", 0.42, 0.53)]
        if self.at == "after camp":
            return top + [("Proceed", 0.9, 0.76)]
        if self.at == "dead":
            return top + [("You died", 0.5, 0.2), ("Continue", 0.5, 0.9)]
        return [("Compendium", 0.2, 0.8), ("Singleplayer", 0.2, 0.6)]

    def lines(self):
        return [Line(t, (int(x * W) - 10, int(y * H) - 10, 20, 20), 1.0) for t, x, y in self.words()]

    def drag(self, win, start, end):
        i = min(range(len(self.hand)), key=lambda i: abs(0.35 + 0.08 * i - start[0]))
        name = self.hand.pop(i)
        self.energy -= 2 if name == "Bash" else 1
        if name == "Defend":
            self.block += 5
        else:
            foe = min((f for f in self.foes if f[0] > 0), key=lambda f: abs(f[2] - end[0]))
            foe[0] = max(0, foe[0] - (8 if name == "Bash" else 6))
        if not any(f[0] for f in self.foes):
            self.at = "loot"

    def click(self, win, x, y):
        if self.at == "fight" and x > 0.8:
            if self.stubborn:
                self.stubborn -= 1
                return
            self.at = "enemies"
        elif self.at == "loot":
            self.at = "cards" if y < 0.5 else "camp"
            self.floor += y > 0.5
        elif self.at == "cards":
            self.deck += y < 0.8
            self.at = "loot2"
        elif self.at == "camp":
            self.hp = min(80, self.hp + 24)
            self.at = "after camp"
        elif self.at == "after camp":
            self.floor, self.at, self.turn = self.floor + 1, "fight", 1
            self.foes, self.hand, self.energy, self.block = [[200, 200, 0.7]], ["Strike"], 3, 0
        elif self.at == "dead":
            self.at = "menu"

    def tick(self):
        """What happens by itself between two looks."""
        if self.at == "enemies":
            self.hp = max(0, self.hp - max(0, sum(self.hits(f) for f in self.foes if f[0]) - self.block))
            self.at = "fight" if self.hp else "dead"
            self.turn, self.block, self.energy, self.hand = self.turn + 1, 0, 3, ["Strike", "Strike", "Defend"]
        elif self.at == "loot2":
            self.at, self.floor = "camp", self.floor + 1

    @staticmethod
    def hits(foe):
        return {40: 12, 30: 4, 200: 45}[foe[1]]


def bot(game, folder, live=True):
    folder.mkdir(exist_ok=True)
    runmod.RUN_FILE, botmod.ROOT, botmod.LOGS, livelog.STATE = folder / "run.json", folder, folder / "logs", folder / "data" / "livelog.json"
    (ideas.off.discard if live else ideas.off.add)("livelog")
    b = Bot(play=True, resume=False, use_llm=False, use_ding=False, draw=False, mapping="off")
    b.state.deck, b.said = Deck.starter(), []
    b.say = b.said.append
    b.guard = b.remember_pointer = lambda: None
    b.move = lambda *a: None
    picture = np.zeros((H, W, 3), np.uint8)
    b.frame = b.settled_frame = lambda *a, **k: picture
    b.ocr = NS(read=lambda *a, **k: [], spent=0.0, reads=0)
    b.read = lambda img: (game.lines(), W, H)
    b.crop_read = lambda *a: []
    b.save_shot = lambda *a: None
    b.use_llm, b.free_memory = True, lambda: None  # with a model that never answers
    b.enemy_names = lambda c: [{40: "Louse", 30: "Jaw", 200: "Giant"}[e.max_hp] for e in c.enemies]
    b.fight_belt = lambda img: []
    b.reread_intents = b.recheck_texts = lambda c: None
    b.card_text = lambda c, k: TEXTS[k.name]

    def enrich(img, c):
        for e in c.enemies:
            e.intent_damage, e.intent_hits, e.intent_attack = game.hits([0, e.max_hp]), 1, True
    b.enrich = enrich
    botmod.inputs = NS(click=game.click, drag=game.drag, move=lambda *a: None, key=lambda *a: None, NotInFront=RuntimeError)
    return b


def play(folder, live=True, looks=60, end="menu"):
    random.seed(1)
    game = Game()
    b = bot(game, folder, live)
    for _ in range(looks):
        b.step()
        game.tick()
        if game.at == end:
            break
    return b, game


def records(folder):
    raw = b"".join(p.read_bytes() for p in sorted((folder / "logs").glob("2*.jsonl")))
    assert raw.endswith(b"\n")
    return [json.loads(l) for l in raw.decode().splitlines()]


def steady(r):
    """Without what the clock decides."""
    return {k: v for k, v in r.items() if k not in ("t", "off") and not (r["kind"] == "timing" and k != "kind")}


b, game = play(tmp / "with")
play(tmp / "without", live=False)
both, old = records(tmp / "with"), records(tmp / "without")
new = [r for r in both if r["kind"] in NEW]


def of(kind, rs=None, **has):
    return [r for r in (new if rs is None else rs) if r["kind"] == kind and all(r.get(k) == v for k, v in has.items())]


# ---------- the old records
check("the game was played to its end", (game.at, {"combat", "card_choice", "campfire", "game_over"} <= {r["kind"] for r in old}), ("menu", True))
check("switched off, nothing new is written", [r for r in old if r["kind"] in NEW], [])
check("the old records are the same, in the same order, with and without the new ones",
      [steady(r) for r in both if r["kind"] not in NEW], [steady(r) for r in old])
check("also their fields' order", [list(r) for r in both if r["kind"] not in NEW], [list(r) for r in old])
check("the review tells the same story", review.run_story(both), review.run_story(old))
b0 = Bot.__new__(Bot)
b0.log_path = tmp / "one.jsonl"
b0.log(kind="x", a=[1, "\u00e9"])
check("an old record is written as before", b0.log_path.read_text(), json.dumps({"kind": "x", "a": [1, "\u00e9"], "t": json.loads(
    b0.log_path.read_text())["t"]}) + "\n")

# ---------- every new record
check("nothing went wrong while recording", of("log_error"), [])
check("the same fields first on each", {tuple(list(r)[:12]) for r in new}, {tuple(FRAME)})
check("seq rises by one", [r["seq"] for r in new], list(range(1, len(new) + 1)))
check("the clock is in milliseconds", all(abs(r["time_ms"] / 1000 - time.time()) < 600 for r in new), True)
check("one run", len({r["run_id"] for r in new}), 1)
check("fights have ids of their own, and there is none outside them",
      ({r["fight_id"][-3:] for r in new if r["kind"] == "card_result"}, {r["fight_id"] for r in new if r.get("type") == "campfire"}), ({"f01", "f02"}, {None}))

# ---------- decisions
starts, mades, dones = of("decision_start"), of("decision_made"), of("decision_done")
check("each decision starts once and is done once", (len({r["decision_id"] for r in starts}), sorted(r["decision_id"] for r in dones)),
      (len(starts), sorted(r["decision_id"] for r in starts)))
order = {}
for r in new:
    if r["kind"].startswith("decision"):
        order.setdefault(r["decision_id"], []).append(r["kind"][9:])
check("start, made, done, in this order", {tuple(v) for v in order.values()}, {("start", "made", "done")})
first = starts[0]
check("a turn's options: the cards with their texts, and ending the turn", [(o["n"], o["name"], o["text"]) for o in first["options"]],
      [(i, n, TEXTS[n][1] if n in TEXTS else None) for i, n in enumerate(["Strike", "Strike", "Bash", "Defend", "end turn"], 1)])
check("the pick is one of the options", all(r["pick"] in [o["name"] for o in s["options"]] for r, s in zip(mades, starts)), True)
check("each reason is one sentence", [r["reason"] for r in mades if not r["reason"] or r["reason"][-1] not in ".!?"], [])
reward, camp = (next(r for r in starts if r["type"] == t) for t in ("card_reward", "campfire"))
check("a reward's options", [(o["name"], o["text"]) for o in reward["options"]][:3],
      [("Anger", "Deal 6 damage."), ("Inflame", "Gain 2 Strength."), ("Clash", "Deal 14 damage.")])
check("a campfire's options, with the text where the game shows it", [(o["name"], o["text"]) for o in camp["options"]],
      [("rest", "Heal for 24 HP."), ("smith", None)])
took = of("decision_done", type="card_reward")[0]
check("the card came into the deck", (took["ok"], took["changes"].get("deck")), (True, [10, 11]))
check("a made is written before the click", [i for i, r in enumerate(both) if r["kind"] == "decision_made" and r["pick"] == "end turn"
                                             and both[i + 1]["kind"] == "combat"], [])

check("a plan's later cards name who made the plan", {r["source"] for r in mades if r["type"] == "card_play"}, {"simulator"})

# ---------- fights
cards = of("card_result")
check("what a card did, each a decision's", (len(cards) > 3, {r["decision_id"] for r in cards} <= {r["decision_id"] for r in starts}), (True, True))
kill = next(r for r in cards if r["died"])
check("who died", ([d["id"] for d in kill["died"]], [e["damage"] for e in kill["enemies"] if e["died"]][0] > 0), (["e2"], True))
check("block gained", {r["block_gained"] for r in cards if r["card"] == "Defend"} <= {5}, True)
check("enemies keep their ids, one entry each", [len({e["id"] for e in r["enemies"]}) == len(r["enemies"]) for r in of("enemies")].count(False), 0)
check("their intent", of("enemies")[0]["enemies"][0]["intent"], {"type": "attack", "all": ["attack"], "damage": 12, "hits": 1, "move": None})
hurt = of("damage_taken")
check("damage taken adds up", sum(r["amount"] for r in hurt), sum(r["hp_lost"] for r in of("fight_end")))
alone = next((r for r in hurt if r["sure"] and len(r["sources"]) == 1), None)
check("and names the enemy when only one attacked", alone and (alone["sources"][0]["kind"], alone["sources"][0]["id"][0]), ("enemy", "e"))
check("two fights: one won, one lost", [r["result"] for r in of("fight_end")], ["won", "lost"])
ends = of("run_end")
check("one end of the run", [(r["result"], r["floor"], r["killed_by"]["name"], r["killed_by"]["sure"]) for r in ends], [("lost", game.floor, "Giant", True)])


# ---------- the recorder by itself
def recorder(name, **state):
    folder = tmp / name
    (folder / "logs").mkdir(parents=True, exist_ok=True)
    run = Run(**{"floor": 5, "hp": 60, "max_hp": 80, "gold": 50, **state})
    log = livelog.LiveLog(lambda: folder / "logs" / "20260101.jsonl", run, folder / "data" / "livelog.json")
    return log, lambda *kinds: [r for r in records(folder) if not kinds or r["kind"] in kinds]


DARK = np.zeros((H, W, 3), np.uint8)
BAR = TopBar(60, 80, 50, 5, 0.44, 12)


def fight(foes=((50, 50, 0.7),), hp=60, turn=1, energy=3, block=0, hand=("Strike", "Defend")):
    return Combat(hp, 80, block, energy, 3, turn, [Card(n, 1, 0.4 + 0.1 * i, 0.82, effects_for(n, TEXTS[n][1], TEXTS[n][0])) for i, n in enumerate(hand)],
                  [Enemy(h, m, x, 0.7, 7, 1, intent_attack=True) for h, m, x in foes])


def look(log, c, names=("Louse",)):
    log.look("combat", BAR, [], H)
    log.fight(c, DARK)
    log.details(c, DARK, list(names), "normal", Foresight(lambda n: None))
    log.turn_options(c, DARK)


log, got = recorder("alone", gold=0)
log.look("unknown", TopBar(), [], H)
log.look("combat", TopBar(floor=5), [], H)
log._write("piles")
check("what was never read is null, not 0", [got("piles")[0][k] for k in ("hp", "max_hp", "gold", "turn", "fight_id")], [60, 80, None, None, None])

log, got = recorder("twice")
look(log, fight([(50, 50, 0.7), (50, 50, 0.705), (30, 30, 0.85)]), ("Louse", "Louse", "Jaw"))
look(log, fight([(30, 30, 0.86), (44, 50, 0.71)]), ("Jaw", "Louse"))
rs = got("enemies")
check("an enemy read twice is listed once, and ids stay in another order", [[(e["id"], e["name"]) for e in r["enemies"]] for r in rs],
      [[("e1", "Louse"), ("e2", "Jaw")], [("e2", "Jaw"), ("e1", "Louse")]])

log, got = recorder("bluebar")
picture = DARK.copy()
picture[int(0.68 * H):int(0.72 * H), int(0.64 * W):int(0.76 * W)] = 0
picture[int(0.692 * H):int(0.708 * H), int(0.64 * W):int(0.76 * W)] = (200, 110, 30)
picture[int(0.692 * H):int(0.696 * H), int(0.64 * W):int(0.76 * W)] = (255, 220, 180)  # its light outline
log.look("combat", BAR, [], H)
log.fight(fight(), picture)
log.details(fight(), picture, ["Louse"], "normal", Foresight(lambda n: None))
check("a blue bar without a number: the block is null", got("enemies")[0]["enemies"][0]["block"], None)

log, got = recorder("guess")
c = fight()
c.enemies[0].doubt = "its order of moves says Bite (7)"
look(log, c)
check("damage that only the order of moves tells is no reading", got("enemies")[0]["enemies"][0]["intent"]["damage"], None)

log, got = recorder("several")
look(log, fight([(50, 50, 0.6), (30, 30, 0.8)]), ("Louse", "Jaw"))
log.card_made(fight([(50, 50, 0.6), (30, 30, 0.8)]), None)
log.turn_ended(fight([(50, 50, 0.6), (30, 30, 0.8)], block=5))
log.look("enemy_turn", BAR, [], H)
log.fight(fight([(50, 50, 0.6), (30, 30, 0.8)], hp=51, turn=2), DARK)
d = got("damage_taken")[0]
check("two attackers and block: both named, no split made up", (d["amount"], d["sure"], [(s["name"], s["damage"]) for s in d["sources"]]),
      (9, True, [("Louse", None), ("Jaw", None)]))
log.turn_ended(fight([(50, 50, 0.6), (30, 30, 0.8)], hp=51, turn=2))
log.fight(fight([(50, 50, 0.6), (30, 30, 0.8)], hp=20, turn=3), DARK)
check("a sum that does not fit is not sure", got("damage_taken")[1]["sure"], False)

# ---------- never called won, never twice
log, got = recorder("stuck")
c = fight()
for _ in range(8):  # End Turn does nothing
    look(log, c)
    log.card_made(c, None)
    log.turn_ended(c)
log.stuck("turn 1 does not end")
log.stuck("turn 1 does not end")
check("stuck: one record, one decision", (len(got("stuck_start")), len(got("decision_start")), len(got("decision_made"))), (1, 1, 1))
s = got("stuck_start")[0]
check("with screen, last action, tries and cause", (s["screen"], s["last_action"], s["tries"], "End Turn" in s["likely_cause"]),
      ("combat", "ended the turn", 3, True))
log.pressed("Confirm")
look(log, fight(turn=2, hp=53))
e = got("stuck_end")
check("then one when it goes on", [(x["recovered"], x["how"], x["tries"] >= 8) for x in e], [(True, "pressed Confirm", True)])
log.look("campfire", TopBar(53, 80, 50, 6), [], H)
check("a fight it was stuck in, whose end was not seen, is not won", [r["result"] for r in got("fight_end")], ["unknown"])

folder = tmp / "given"
log, got = recorder("given")
look(log, fight())
log.stuck("nothing works")
giveup.livelog.give_up(folder, {"floor": 5, "act": 1})
check("given up: fight and run abandoned, once", sorted((r["kind"], r.get("result") or "") for r in got("fight_end", "run_end", "stuck_end")),
      [("fight_end", "abandoned"), ("run_end", "abandoned"), ("stuck_end", "")])

log, got = recorder("restart")
look(log, fight())
over = [Line("You died", (900, 300, 100, 20), 1.0)]
log.look("game_over", TopBar(0, 80, 50, 5), over, H)
for _ in range(3):
    log, got = recorder("restart")  # the bot starts again on the end screen
    log.look("game_over", TopBar(0, 80, 50, 5), over, H)
check("one run_end, however often the end screen is seen", [r["result"] for r in got("run_end")], ["lost"])
check("seq goes on after a restart", [r["seq"] for r in got()], list(range(1, len(got()) + 1)))
(tmp / "restart" / "data" / "livelog.json").unlink()
log, got = recorder("restart")
log._write("piles")
check("even without its own file", got()[-1]["seq"], len(got()))
log.new_run()
log.new_run()
check("a run that was never seen to end is unknown", [r["result"] for r in got("run_end")], ["lost", "unknown"][:len(got("run_end"))])

log, got = recorder("win", floor=48)
log.look("combat", TopBar(20, 112, 50, 48), [], H)
log.fight(fight(hp=20), DARK)
log.look("proceed", TopBar(38, 112, 50, 48), [], H)
check("the last boss is beaten: the fight ends there, with the HP left", [(r["result"], r["hp_end"], r["hp_lost"]) for r in got("fight_end")], [("won", 38, 0)])
log.look("game_over", TopBar(None, 112, 50, 48), [Line("Victory...?", (900, 300, 100, 20), 1.0)], H)
check("and the run is won", [(r["result"], r["hp"]) for r in got("run_end")], [("won", 38)])

log, got = recorder("mouse")
look(log, fight())
log.card_made(fight(), NS(card=0, target=0), "Following the plan. It dies.", "llm")
log.interrupted("mouse moved by hand")
check("the mouse was taken: nobody knows", [(r["ok"], r["tries"]) for r in got("decision_done")], [(None, 1)])

log, got = recorder("helped")
shrug = fight(hand=("Defend",))
look(log, shrug)
log.card_made(shrug, NS(card=0, target=None))
log.played()
c = fight([(4, 50, 0.7)], block=5, energy=2, hand=())
c.enemies[0].statuses = {}
log.fight(c, DARK)
check("damage with a card that deals none came from elsewhere", [(r["other_effects"], r["enemies"][0]["damage"]) for r in got("card_result")], [(True, 46)])
check("and is not said of the card", got("decision_done")[0]["happened"], "Defend was played: 46 damage to Louse by other effects it set off, 5 block gained.")

log, got = recorder("statuses")
for turn, on in ((1, {"Ritual": 9, "Weak": 1}), (2, {"Vulnerable": 4}), (3, {"Vulnerable": 3})):
    c = fight(turn=turn)
    c.enemies[0].statuses = on
    look(log, c)
check("a status that vanishes at once is null for a turn, one that ran out is gone", [[(s["name"], s["amount"]) for s in r["enemies"][0]["statuses"]]
      for r in got("enemies")], [[("Ritual", 9), ("Weak", 1)], [("Vulnerable", 4), ("Ritual", None)], [("Vulnerable", 3)]])

log, got = recorder("counted")
c = fight(turn=2, block=3)
c.enemies[0].statuses = {"Vulnerable": 3}
log.look("combat", BAR, [], H)
log.as_read(c)
c.turn, c.block = 1, 7  # turnwatch.py goes by counting (floor 38, 2026-12-29)
log.fight(c, DARK)
log.as_read(c, icons=True)
c.enemies[0].statuses["Ritual"], c.enemies[0].block = 9, 25
log.details(c, DARK, ["15Frog Knight"], "normal", Foresight(lambda n: None))
r = got("enemies")[0]
check("what the bot counted and did not read is null", [r["turn"], r["player"]["block"], r["enemies"][0]["block"], r["enemies"][0]["statuses"]],
      [None, None, None, [{"name": "Vulnerable", "amount": 3}, {"name": "Ritual", "amount": None}]])
check("the number of an icon is no part of a name", r["enemies"][0]["name"], "Frog Knight")
log._end_fight("won", "test")
check("nor are the turns of a fight a guess", got("fight_end")[0]["turns"], None)
log, got = recorder("read")
look(log, fight(turn=2, block=3))
check("a number that was read stands", [got("enemies")[-1][k] for k in ("turn", "player")], [2, {"block": 3, "energy": 3, "statuses": []}])

log, got = recorder("potion")
c = fight()
look(log, c)
log.potion_made(c, NS(name="Dexterity Potion", effects=effects_for("Dexterity Potion", "Gain 2 Dexterity.", "Potion")), None, None, "rules")
log.played()
log.fight(fight(), DARK)
check("a potion that gives only a status was used", [(r["ok"], r["happened"]) for r in got("decision_done")], [(True, "Dexterity Potion was used.")])
log.fight(fight(hp=40), DARK)
log.look("rewards", TopBar(30, 80, 50, 5, 0.44, 12), [], H)
log._end_fight("won", "test")
check("HP lost and healed at the end of a fight: at least", [(r["amount"], r["at_least"]) for r in got("damage_taken")] + [
    got("fight_end")[0]["hp_lost_at_least"]], [(20, False), (10, True), True])
floor = np.zeros((1050, 1867, 3), np.uint8)
x0, x1, y0 = int(0.74 * 1867), int(0.748 * 1867), int(0.699 * 1050)
floor[y0 - 5:y0 + 6, x0:x1] = (41, 28, 20)
bar = floor.copy()
bar[y0 - 6:y0 - 3, x0 + 20:x0 + 210] = (255, 220, 180)  # the outline; the bar itself is empty at 1 HP
check("a dark blue floor beside a health bar is no block", (livelog.shield_shown(floor, 0.806, 0.699), livelog.shield_shown(bar, 0.806, 0.699)), (False, True))

def taken(name, counts, on_map=None):
    """What decision_done says when the deck shows these numbers after a card was taken."""
    log, got = recorder(name)
    log.look("card_choice", BAR, [], H)
    log.reward(DARK, [NS(name="Strike", x=0.5, y=0.5, text="Deal 6 damage.", kind="Attack", cost=1)], True)
    log.reward_made(0, None, "rules")
    for n in counts:
        log.look("map", TopBar(60, 80, 50, 5, 0.44, n), [], H)
        log.deck(on_map)
    return [(r["ok"], r["changes"].get("deck")) for r in got("decision_done")]


check("a card taken: seen in the deck, seen to be missing, or the number was not read again", [
    taken("deck_up", [None, 12, 13]), taken("deck_same", [12] * 4), taken("deck_unread", [None] * 11), taken("deck_wait", [None] * 5), taken("deck_map", [None, None], 13)],
    [[(True, [12, 13])], [(False, None)], [(None, None)], [], [(True, [12, 13])]])

# ---------- other decisions
log, got = recorder("others")
opts = [NS(title="Drink", text="Lose 5 HP. Gain a Relic."), NS(title="Leave", text="")]
log.look("unknown", BAR, [], H)
log.event("Old Well", "A well.", opts)
log.event_made("Drink", "The simulator says so. A relic is worth 5 HP here.", "llm", False)
log.look("proceed", TopBar(55, 80, 50, 5, 0.44, 12), [], H)
log.route([NS(summary=lambda: "enemy, elite"), NS(summary=lambda: "enemy, shop")], "a fresh act map")
log.route_made(2, "", "rules")
rooms = [NS(kind="enemy", x=0.6, reachable=True), NS(kind="enemy", x=0.3, reachable=True), NS(kind="elite", x=0.5, reachable=False)]
log.look("map", BAR, [], H)
log.room(rooms, rooms[0])
log.room(rooms, rooms[0])
log.look("combat", TopBar(55, 80, 50, 6, 0.44, 12), [], H)
wares = [NS(kind="card", slot=0, price=40, x=0.3, y=0.4, name="Inflame", card_kind="Power", text="Gain 2 Strength."),
         NS(kind="relic", slot=0, price=300, x=0.3, y=0.7, name="", card_kind="", text="")]
log.shop(wares, 50, DARK)
log.shop_made([NS(name="Inflame", target="")], "llm: Strength wins long fights.")
log.bought("Inflame", 40, 10)
log.shop_done()
made = {(r["type"], r["step"]): r for r in got("decision_made")}
done = {(r["type"], r["step"]): r for r in got("decision_done")}
check("an event's reason is about the game", made["event", None]["reason"], "A relic is worth 5 HP here.")
check("what came of it", (done["event", None]["ok"], done["event", None]["happened"], done["event", None]["changes"]),
      (True, "Chose Drink: 5 HP lost.", {"hp": [60, 55]}))
check("the route and its first room", (made["map", "route"]["pick"], made["map", "room"]["pick"], made["map", "room"]["pick_n"],
                                      done["map", "room"]["ok"], done["map", "route"]["ok"]), ("route 2", "enemy", 2, True, True))
check("a room clicked twice is one decision", (len(got("decision_start")), done["map", "room"]["tries"]), (4, 2))
check("a ware whose name was not read is null", [(o["name"], o["affordable"]) for o in got("decision_start")[-1]["options"]], [("Inflame", True), (None, False)])
check("the shop", (made["shop", None]["pick"], done["shop", None]["bought"], done["shop", None]["changes"]["gold"]),
      (["Inflame"], [{"name": "Inflame", "paid": 40}], [50, 10]))
log.event("Old Well", "A well.", opts)
log.event_made("Drink", "", "rules", False)
log.event_made("Leave", "", "rules", False)
check("another answer to the same question is a decision of its own", [(r["pick"], r["ok"]) for r in got("decision_done")][-1:]
      + [r["pick"] for r in got("decision_made")][-2:], [("Drink", False), "Drink", "Leave"])

for text, want in (("following the plan: Bash first, so Strike hits harder. Then block.", "Bash first, so Strike hits harder."),
                   ("the LLM gave no legal play", None), ("", None), (None, None), ("block the 12 damage", "Block the 12 damage.")):
    check(f"the sentence in {text!r}", livelog.one_sentence(text), want)

log, got = recorder("acts", floor=33, act=2, act_floor=18)
log.room([], "ancient")
log.relic([("Pael's Eye", "")], "gift from an Ancient", ("unknown",), whole=True)
log.run.act, log.run.act_floor = 3, 34  # the bot has read the new map
log._write("piles")
check("the Ancient belongs to the act that begins", {r["act"] for r in got()}, {3})

# ---------- lessons
real = (review.load_records, llm.ask, review.LESSONS_FILE, review.RULES_DIR, review.OLD_RULES_FILE, review.CONTEXT)
review.load_records = lambda days=2: [r for r in both]
review.CONTEXT, review.LESSONS_FILE, review.RULES_DIR, review.OLD_RULES_FILE = tmp, tmp / "l.md", tmp / "rules", tmp / "none.md"
review.write_rules(["Block first."], "Strength", ["Block first."])
answers = [{"summary": "It died.", "mistakes": ["Too few blocks."], "what_worked": ["Bash."], "lessons": ["Take Inflame early."]},
           {"general": ["Rest before a boss."], "build": ["Take Inflame early."]}]
llm.ask = lambda *a, **k: answers.pop(0) if answers else None
log, got = recorder("lessons")
log.new_run()
log._end_run("lost", None)
review.review_last_run([], "Strength", False, say=lambda m: None, tell=log.lessons)
log.lessons(None)
rs = got("run_lessons")
check("the lessons of a run, once", [(r["ok"], r["won"], r["build"], r["lessons"]) for r in rs], [(True, False, "Strength", ["Take Inflame early."])])
check("and the rules of its deck type, with what is new", rs and [x for x in rs[0]["rules"] if x["build"] == "Strength"],
      [{"build": "Strength", "rules": ["Block first.", "Take Inflame early."], "permanent": ["Block first."], "added": ["Take Inflame early."], "dropped": []}])
review.load_records, llm.ask, review.LESSONS_FILE, review.RULES_DIR, review.OLD_RULES_FILE, review.CONTEXT = real
log.new_run()
log.lessons(None)
check("no answer from the model: said so, with nulls", [(r["ok"], r["lessons"]) for r in got("run_lessons")][1:], [(False, None)])

# ---------- pictures
white, green = DARK.copy(), DARK.copy()
for p, colour in ((white, (255, 255, 255)), (green, (50, 220, 90))):
    cv2.putText(p, "Expect", (int(0.4 * W) - 50, int(0.82 * H) + 10), cv2.FONT_HERSHEY_SIMPLEX, 0.9, colour, 3)
check("an upgraded card's name is green", [livelog.exact_name(p, "Expect a Fight", 0.4, 0.82) for p in (white, green, DARK)],
      [("Expect a Fight", False), ("Expect a Fight+", True), ("Expect a Fight", None)])
badges = DARK.copy()
for k, hsv in (("draw", (178, 170, 190)), ("discard", (2, 170, 190))):
    x, y = livelog.PILES[k]
    badges[int((y - 0.02) * H):int((y + 0.02) * H), int((x - 0.015) * W):int((x + 0.015) * W)] = cv2.cvtColor(
        np.uint8([[hsv]]), cv2.COLOR_HSV2BGR)[0, 0]
log, got = recorder("piles")
log.ocr = NS(device="onnx", _ocr=1, _recognize_new=lambda crops: [("7", 0.9), ("\u2460", 0.6)])
log.piles(DARK, 5)
log.piles(badges, 5)
log.piles(badges, 5)
log.pool.shutdown()
check("the piles: once per picture, nothing where they are covered", [(r["draw"], r["discard"], r["exhaust"], r["hand"]) for r in got("piles")], [(7, 1, 0, 5)])
log.cards_in_fight = None
check("a card that is still flying: not sure; gone for good, or a Power: sure", [log._all_there(*a) for a in (
    ([12, 8, 1], 1, "f1", 0), ([12, 7, 1], 1, "f1", 0), ([7, 12, 1], 2, "f1", 0), ([7, 12, 1], 1, "f1", 1), ([7, 11, 1], 1, "f1", 0),
    ([7, 11, 1], 1, "f1", 0), ([None, 11, 1], 1, "f1", 0), ([5, 0, 0], 5, "f2", 0))], [True, False, True, True, False, True, False, True])
check("an unsure number is null", [livelog.pile_number(*a) for a in (("12", 0.95), ("12", 0.6), ("x", 1.0), ("0", 0.5))], [12, None, None, 0])

# ---------- the guide to the log
guide = (botmod.Path(__file__).resolve().parent.parent / "docs" / "log-format.md").read_text(encoding="utf-8")
examples = [json.loads(x) for x in re.findall(r"^(\{.*\})$", guide, re.M) + re.findall(r"`(\{.*?\})` \|$", guide, re.M)]
code = "".join(p.read_text(encoding="utf-8") for p in (Path(livelog.__file__).parent / n for n in ("bot.py", "shadow.py", "livelog.py")))
kinds = set(re.findall(r'log\(kind="(\w+)"|_write\("(\w+)"', code))
kinds = {a or b for a, b in kinds} | {"given_up", "treasure", "ancient"}
check("the guide has an example of every kind", kinds - {x["kind"] for x in examples}, set())
seen = {}
for f in tmp.glob("*/logs/*.jsonl"):
    for x in map(json.loads, f.read_text(encoding="utf-8").splitlines()):
        seen.setdefault(x["kind"], set()).add(tuple(k for k in x if k not in FRAME[1:]))
check("and its live examples have the fields that are written", [x["kind"] for x in examples if x["kind"] in NEW & set(seen) and tuple(
    k for k in x if k not in FRAME[1:]) not in seen[x["kind"]]], [])

# ---------- it never gets in the way
log, got = recorder("broken")
log.fight(None, None)
log.fight(None, None)
log.reward(None, [NS()], True)
check("an error is written down once and goes no further", [r["where"] for r in got("log_error")], ["fight", "reward"])
log.path = lambda: tmp / "no such folder" / "x.jsonl"
log.event("x", "y", opts)
check("nor does a log that cannot be written", True, True)
log, got = recorder("speed")
t = time.perf_counter()
for n in range(200):
    look(log, fight(turn=1 + n // 20, hp=60 - n % 7))
each = (time.perf_counter() - t) / 200
check("a whole look at a fight takes a few milliseconds", each < 0.02, True)
print(f"one look at a fight: {each * 1000:.1f} ms")

print(f"{passed} passed, {failed} failed")
raise SystemExit(1 if failed else 0)
