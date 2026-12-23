"""Act 3's bosses and elites (run: python -m tests.test_act3). Monsters are made up here where the data is not needed."""

import contextlib
import io
import random

from stsbot import brain, lookahead as la, newer
from stsbot.cards import Effects
from stsbot.foresee import Foresight, Seen
from stsbot.planner import plan_turn
from stsbot.turnwatch import TurnWatch

with contextlib.redirect_stdout(io.StringIO()):  # its helpers; its own checks run on their own
    from tests.test_mechanics import anger, bludgeon, card, defend, fight, foe, gives, monster, played, strike

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def bash(): return card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")
def inflame(): return card("Inflame", 1, "Gain 2 Strength.", "Power")


RULES = {"Strike": la.CardRule(strike().effects, 1), "Defend": la.CardRule(defend().effects, 1),
         "Bash": la.CardRule(bash().effects, 2), "Burn": la.CardRule(Effects(kind="Status", unplayable=True, known=True, end_hurt=2), None),
         "Wound": la.CardRule(Effects(kind="Status", unplayable=True, known=True), None)}


def world(*foes, hand=(), draw=("Strike",) * 10):
    w = la.Fight(dict(RULES), list(foes), random.Random(1), 60, 80, list(draw))
    w.hand, w.energy = list(hand), 3
    return w


HIT = {"id": "HIT", "damage": 10, "intents": ["SingleAttack"]}
SAME = {"initial": "HIT", "states": {"HIT": {"type": "move", "next": "HIT"}}}

# ---------- Artifact
c = fight([bash(), strike()], foe(200, Artifact=1))
check("Artifact: no Vulnerable to count on", "deal 14" in plan_turn(c).why, True)
f = la.Foe(None, 100, 100)
f.artifact = 1
w = world(f, hand=["Bash", "Bash"])
w.energy = 4
w.play(0, 0)
first = f.vuln
w.play(0, 0)
check("turns ahead: it swallows one debuff", (first, f.vuln, f.artifact), (0, 2, 0))
MECHA = monster("mecha", [("Artifact", 3)])
tw = TurnWatch()
c = fight([bash()], foe(300))
tw.traits(c, [MECHA])
one = c.enemies[0].statuses["Artifact"]
tw.aimed(c, 0, c.hand[0].effects)
c = fight([bash()], foe(290))
tw.traits(c, [MECHA])
check("counted when the icon is not read", (one, c.enemies[0].statuses["Artifact"]), (3, 2))

# ---------- Test Subject
SUBJECT = monster("subject", [("Adaptable", 1), ("Enrage", 2)], [{**HIT, "id": "BITE"}, {**HIT, "id": "CLAW", "hits": 3, "grows": True},
                                                               {**HIT, "id": "LACERATE"}],
                  {"initial": "BITE", "states": {i: {"type": "move", "next": i} for i in ("BITE", "CLAW", "LACERATE")}},
                  lives={"100": (200, "CLAW"), "200": (300, "LACERATE")})
check("lives left and first move of each", [newer.life(SUBJECT, hp) for hp in (100, 200, 300)], [(2, None), (1, "CLAW"), (0, "LACERATE")])


def subject(hp, most, damage=20, **statuses):
    e = foe(hp, damage, **statuses)
    e.max_hp = most
    return e


def told(most):
    c = fight([], subject(50, most, Nemesis=1))
    TurnWatch().traits(c, [SUBJECT])
    return c.enemies[0].statuses


check("each life has its own powers", [told(m) for m in (100, 200, 300)],
      [{"Adaptable": 2, "Enrage": 2}, {"Adaptable": 1, "Painful Stabs": 1}, {"Nemesis": 1}])
c = fight([strike(), inflame(), defend()], subject(6, 100, Adaptable=2))
check("the kill is not the end: then the Power, no block", played(c)[:2] in (["Strike", "Inflame"], ["Inflame", "Strike"]), True)
c = fight([inflame()], subject(0, 100, Adaptable=2))
check("between two lives: Powers", played(c), ["Inflame"])
c = fight([defend()], subject(80, 100, damage=10, Enrage=3))
check("Enrage: a Skill makes this attack bigger", "take 8 of 13" in plan_turn(c).why, True)
f = la.Foe(SUBJECT, 6, 100, "BITE")
w = world(f, hand=["Defend", "Strike"])
w.play(0, None)
check("turns ahead: a Skill makes it stronger", (f.strength, w.attack(f)), (2, (12, 1)))
w.play(0, 0)
over = w.over
w.end_turn()
check("turns ahead: it comes back with 200 HP, no Strength and other moves",
      (over, w.hp, f.hp, f.strength, f.enrage, f.stabs, w.attack(f)), (False, 60, 200, 0, 0, True, (10, 3)))
w.end_turn()
check("one hit more each turn, a Wound for each that costs HP",
      (w.attack(f), sum(n == "Wound" for n in w.hand + w.draw + w.discard)), ((10, 4), 3))
f = la.Foe(SUBJECT, 300, 300, "LACERATE")
w = world(f)
ghosts = []
for _ in range(4):
    w.hp = 60
    w.end_turn()
    ghosts.append(f.ghost)
check("turns ahead: Intangible every other turn", ghosts, [1, 0, 1, 0])
fs = Foresight(lambda n: SUBJECT)
fs.look(1, [Seen("subject", 100, 20, 10)], 50, 0)
fs.look(2, [Seen("subject", 200, 200, 10, 3)], 50, 0)
check("its new life starts with its own move", fs.states(0), {"CLAW"})
fs.look(3, [Seen("subject", 200, 150, 10, 4)], 50, 0)
check("and more hits fit it", fs.states(0), {"CLAW"})

# ---------- Queen: Bound cards, and her Amalgam first
QUEEN = monster("queen", moves=[gives("STRINGS", "Chains of Binding", 3, "player"), HIT],
                order={"initial": "STRINGS", "states": {"STRINGS": {"type": "move", "next": "HIT"}, "HIT": {"type": "move", "next": "HIT"}}})
tw = TurnWatch()


def court(*cards, turn=2):
    c = fight(cards, foe(400), turn=turn)
    tw.see(c)
    tw.traits(c, [QUEEN])
    tw.chains(c)
    return c


c = court(strike(), strike(), bash(), defend(), strike())
check("the first three cards are Bound", [h.bound for h in c.hand], [True, True, True, False, False])
check("only one of them in a plan", sum(c.hand[a.card].bound for a in plan_turn(c).actions) <= 1, True)
tw.played(c, 2)
c = court(strike(), strike(), defend(), strike())
check("once it is played no other can be", ([h.bound for h in c.hand], c.bound_used, all(not c.hand[a.card].bound for a in plan_turn(c).actions)),
      ([True, True, False, False], True, True))
check("Qwen4's Strike is the free one, its Bash none", (brain._match_card("Strike", c, 3), brain._match_card("Bash", c, 3)), (3, None))

tw = TurnWatch()
hand = [strike(), defend(), bash(), strike(), defend()]
for h, b in zip(hand, (True, False, True, False, True)):
    h.says_bound = b
s = court(*hand)
check("the texts say which are Bound, not the place in the hand", [h.bound for h in s.hand], [True, False, True, False, True])
tw.played(s, 3)
s = court(strike(), defend(), bash(), defend())
check("a free copy played leaves the Bound ones as they were", ([h.bound for h in s.hand], s.bound_used), ([True, False, True, True], False))
tw.played(s, 0)
s = court(defend(), bash(), defend(), strike())
check("a card drawn later is free", ([h.bound for h in s.hand], s.bound_used), ([False, True, True, False], True))
hand = [strike(), defend(), bash(), strike()]
for h in hand:
    h.says_bound = False
tw = TurnWatch()
check("no text says it: the leftmost three", [h.bound for h in court(*hand).hand], [True, True, True, False])

text = brain.fight_prompt(c, [], ["Queen"], [])
check("it reads which are Bound", ("CHAINS OF BINDING" in text, text.count("(BOUND)")), (True, 2))
w = world(la.Foe(QUEEN, 400, 400, "STRINGS"))
w.end_turn()
check("turns ahead: three Bound cards", [n.endswith(la.BOUND) for n in w.hand], [True] * 3 + [False] * 2)
w.play(0, 0)
check("turns ahead: the others are stuck, the card itself is not renamed for good",
      (w.view().bound_used, w.discard), (True, ["Strike"]))
COURT = monster("queen", moves=[{"id": la.BURN_BRIGHT, "intents": ["Buff"], "effects": [
    {"type": "apply_power", "power": "Strength", "amount": 1, "target": "minion"}]}, {"id": la.ENRAGED, "intents": ["Buff"]}],
    order={"initial": la.BURN_BRIGHT, "states": {la.BURN_BRIGHT: {"type": "conditional" and "move", "next": "B"},
                                                 "B": {"type": "conditional", "branches": [{"to": la.BURN_BRIGHT}, {"to": la.ENRAGED}]},
                                                 la.ENRAGED: {"type": "move", "next": la.ENRAGED}}})
AMALGAM = {**monster("amalgam", [("Minion", 1)], [HIT], SAME), "id": "torch_head_amalgam"}
q, a = la.Foe(COURT, 400, 400, la.BURN_BRIGHT), la.Foe(AMALGAM, 199, 199, "HIT")
w = world(q, a)
w.end_turn()
state = q.state
owed = la._owed(w.foes)
a.hp = 0
w.end_turn()
check("she makes her Amalgam stronger while it lives, then turns to her own attacks", (a.strength, state, q.state), (1, la.BURN_BRIGHT, la.ENRAGED))
check("the Amalgam's HP count beside hers", owed, 599)

# ---------- Aeonglass
GLASS = monster("glass", [("Withering Presence", 1)], [HIT], SAME)
tw = TurnWatch()
c = fight([anger()] * 5, foe(300))
for i in range(4):
    tw.played(c, 0)
tw.traits(c, [GLASS])
check("cards counted since the last Wither", (c.wither, c.withered), (3, 4))
check("it stops before the sixth card", (len(played(c)), len(played(fight([anger()] * 5, foe(300))))), (1, 5))
w = world(la.Foe(GLASS, 300, 300, "HIT"), hand=["Strike", "Strike"])
w.wither, w.withered = 3, 5
w.play(0, 0)
check("turns ahead: the Wither comes", (w.hand, w.withered), (["Strike", "Wither"], 0))
w.end_turn()
check("and hurts", w.hp, 60 - 10 - 3)
data = newer.update([{"name": "Doormaker", "moves": []}, {"name": "Queen", "moves": [{"id": la.BURN_BRIGHT, "effects": []}]}])
check("Aeonglass takes the Doormaker's place", [m["name"] for m in data], ["Queen", "Aeonglass"])
check("without a monster file nothing is made up", newer.update([]), [])

# ---------- Knights, Mecha Knight
SPECTRAL = {**monster("spectral", moves=[gives("HEX", "Hex", 2, "player"), HIT],
                      order={"initial": "HEX", "states": {"HEX": {"type": "move", "next": "HIT"}, **SAME["states"]}}), "id": "spectral_knight"}
s = la.Foe(SPECTRAL, 93, 93, "HEX")
w = world(s, la.Foe(None, 90, 90))
w.end_turn()
w.end_turn()
gone = len(w.hand + w.draw + w.discard)
s.hp = 0
w.end_turn()
check("Hex: cards left in hand are gone, until the knight is dead", (gone, len(w.hand + w.draw + w.discard)), (5, 5))
c = fight([strike()], foe(93), turn=2)
TurnWatch().traits(c, [SPECTRAL])
check("Qwen4 is told", "HEX: every card left" in brain.fight_prompt(c, [], ["Spectral Knight"], []), True)
FLAME = monster("flame", moves=[{**HIT, "effects": [{"type": "add_card", "card": "Burn", "count": 4, "pile": "Hand", "target": "player"}]}], order=SAME)
w = world(la.Foe(FLAME, 300, 300, "HIT"))
w.end_turn()
burns = w.hand.count("Burn")
w.end_turn()
check("four Burns in the hand, and what they cost", (burns, w.hp), (4, 60 - 10 - 10 - 8))

# ---------- a stunned enemy
STUN = monster("eel", [("Shriek", 70)])
tw = TurnWatch()
tw.traits(fight([], foe(84, 22)), [STUN])
c = fight([], foe(65, 6))
tw.traits(c, [STUN])
check("a small number read beside a stunned enemy is no attack", (c.enemies[0].stunned, c.enemies[0].incoming), (True, 0))

print(f"test_act3: {passed} passed, {failed} failed")
