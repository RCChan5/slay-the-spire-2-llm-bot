"""Powers that decide boss and elite fights in acts 1 and 2 (run: python -m tests.test_mechanics)."""

import random
from types import SimpleNamespace as NS

from stsbot.bot import Bot
from stsbot import brain, context as cx, lookahead as la
from stsbot.cards import effects_for, fill_from_known, parse
from stsbot.foresee import Foresight, Seen
from stsbot.handpick import _is_bad
from stsbot.ocr import Line
from stsbot.planner import hp_cost, plan_turn
from stsbot.potions import choose_potion, make_potion
from stsbot.screen import Card, Combat, Enemy, read_combat
from stsbot.turnwatch import TurnWatch

passed = failed = 0
ESCAPE = "Get farther away. Increase Sandpit by 1. Increase the cost of this card by 1."


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def card(name, cost, text, kind):
    return Card(name, cost, 0.4, 0.82, effects_for(name, text, kind))


def strike(): return card("Strike", 1, "Deal 6 damage.", "Attack")
def defend(): return card("Defend", 1, "Gain 5 Block.", "Skill")
def bludgeon(): return card("Bludgeon", 3, "Deal 32 damage.", "Attack")
def anger(): return card("Anger", 0, "Deal 6 damage.", "Attack")
def escape(cost=1): return card("Frantic Escape", cost, ESCAPE, "Status")


def foe(hp, damage=0, hits=1, x=0.7, block=0, **statuses):
    return Enemy(hp, 250, x, 0.7, damage, hits, block=block, statuses={k.replace("_", " "): n for k, n in statuses.items()})


def fight(cards, *foes, statuses=None, turn=3, energy=3, hp=50):
    return Combat(hp, 80, 0, energy, 3, turn, list(cards), list(foes), statuses=statuses or {})


def played(c):
    return [c.hand[a.card].name for a in plan_turn(c).actions]


def monster(id, powers=(), moves=(), order=None, **more):
    return {"id": id, "name": id, "hp": {"min": 20, "max": 250}, "starting_powers": [
        {"power": p, "amount": n} for p, n in powers], "moves": list(moves), "state_machine": order, **more}


def gives(id, power, amount, target, **more):
    return {"id": id, "name": id, "intents": ["Buff"], "effects": [
        {"type": "apply_power", "power": power, "amount": amount, "target": target, **more}]}


# ---------- The Insatiable: Sandpit and Frantic Escape
e = escape().effects
check("Frantic Escape can be played", (e.escape, e.unplayable, e.known), (1, False, True))
check("other status cards still cannot", parse("Slimed", "Status").unplayable, True)
garbled = fill_from_known(parse("farther Get", "Status"), ESCAPE, "Status")
check("a badly read one is known from the card list", (garbled.escape, garbled.unplayable), (1, False))
check("it is not a card to throw away", _is_bad(escape()), False)
check("on the last turn it is played", "Frantic Escape" in played(fight([escape(), strike(), strike(), strike()], foe(200),
                                                                       statuses={"Sandpit": 1})), True)
check("not when the boss dies now", played(fight([escape(3), strike()], foe(6), statuses={"Sandpit": 1})), ["Strike"])
check("with turns to spare the attack comes first", played(fight([escape(), strike()], foe(200), energy=1,
                                                                 statuses={"Sandpit": 5})), ["Strike"])
c = fight([escape(), strike()], foe(200), statuses={"Sandpit": 1})
check("Qwen4 may choose it", brain._match_card("Frantic Escape", c, 3), 0)
check("Qwen4 is told that it dies", "EATEN AND DIE" in brain.fight_prompt(c, [], ["The Insatiable"], []), True)
best = plan_turn(c)
check("a plan without it is sent back once", brain._fight_answer(
    c, {"plan": [{"card": "Strike", "target": 1}]}, best, 0, [])[0], None)
check("the second answer stands", brain._fight_answer(
    c, {"plan": [{"card": "Strike", "target": 1}]}, best, 1, [])[0].action.card, 1)
check("a plan with it is taken", brain._fight_answer(
    c, {"plan": [{"card": "Strike", "target": 1}, {"card": "Frantic Escape"}]}, best, 0, [])[0].action.card, 1)

PIT = monster("pit", moves=[gives("A", "Sandpit", 4, "self")], order={"initial": "A", "states": {
    "A": {"type": "move", "next": "A"}}})
w = TurnWatch()


def pit_on(turn, **statuses):
    c = fight([], foe(200, **statuses), turn=turn)
    w.traits(c, [PIT])
    return c.statuses.get("Sandpit")


check("no Sandpit on turn 1", pit_on(1), None)
check("counted from its first move", [pit_on(t) for t in (2, 3, 4)], [4, 3, 2])
w.played(fight([escape()], foe(200)), 0)
check("a Frantic Escape counts", pit_on(4), 3)
check("the number on screen wins", pit_on(4, Sandpit=2), 2)

rules = {"Strike": la.CardRule(strike().effects, 1)}


def world(*foes, draw=("Strike",) * 10):
    return la.Fight(rules, list(foes), random.Random(1), 60, 80, list(draw))


w = world(la.Foe(None, 200, 200))
w.sandpit, w.energy = 1, 3
w.end_turn()
check("turns ahead: eaten when it runs out", w.hp, 0)
w = world(la.Foe(None, 200, 200))
w.sandpit, w.energy = 1, 3
w.add_escapes(1, w.hand)
w.play(0, None)
check("turns ahead: the card adds a turn and gets dearer", (w.sandpit, [w.rules[n].cost for n in w.discard]), (2, [2]))
w.end_turn()
check("turns ahead: then the player lives", w.hp, 60)

some = [la.from_screen(fight([strike()] + [escape(2)] * n, foe(200), statuses={"Sandpit": 3}),
                       [type("D", (), {"name": "Strike", "kind": "Attack", "text": "Deal 6 damage."})()] * 5, [set()], [""], random.Random(1))
        for n in (0, 1, 2)]
check("six escapes in all, however many are in hand", [sum(n.startswith(la.ESCAPE) for n in f.hand + f.draw) for f in some], [6, 6, 6])

# ---------- Ringing: one card a turn
check("Ringing: one card", len(played(fight([strike(), defend(), defend()], foe(100, 17), statuses={"Ringing": 1}))), 1)
CRY = monster("cry", moves=[gives("CRY", "Ringing", 1, "player"), {"id": "HIT", "damage": 15, "intents": ["SingleAttack"]}],
              order={"initial": "CRY", "states": {"CRY": {"type": "move", "next": "HIT"}, "HIT": {"type": "move", "next": "CRY"}}})
fs = Foresight(lambda n: CRY)
fs.look(1, [Seen("cry", 250, 200)], 50, 0)
fs.look(2, [Seen("cry", 250, 200, 15)], 50, 0)
check("known from its last move", fs.given(), [("Ringing", 1)])

# ---------- Plow and Shriek: stunned at a number of HP
for power in ("Plow", "Shriek"):
    c = fight([strike(), defend(), defend(), defend()], foe(156, 18, **{power: 150}))
    p = plan_turn(c)
    check(f"{power}: a hit that stuns beats three blocks", ("Strike" in played(c), "take 0" in p.why), (True, True))
c = fight([strike(), defend(), defend(), defend()], foe(170, 18, Plow=150))
check("out of reach: block", played(c).count("Defend"), 3)
EEL = monster("eel", powers=[("Shriek", 150)], moves=[{"id": "HIT", "damage": 17, "intents": ["SingleAttack"]}],
              order={"initial": "HIT", "states": {"HIT": {"type": "move", "next": "HIT"}, "STUN_MOVE": {"type": "move", "next": "HIT"}}})
w = TurnWatch()


def eel_at(turn, hp):
    c = fight([], foe(hp, 17), turn=turn)
    w.traits(c, [EEL])
    return c.enemies[0].statuses.get("Shriek"), c.enemies[0].stunned


check("Shriek from the monster data, then stunned for one turn only",
      [eel_at(1, 200), eel_at(2, 160), eel_at(2, 140), eel_at(2, 130), eel_at(3, 130)],
      [(150, False), (150, False), (None, True), (None, True), (None, False)])
fs = Foresight(lambda n: EEL)
fs.look(1, [Seen("eel", 250, 200, 17)], 50, 0)
check("the attack shown before the stun is not expected any more",
      (fs.look(1, [Seen("eel", 250, 140, stunned=True)], 50, 0), fs.states(0)), ({}, {"STUN_MOVE"}))
TERROR = monster("Terror Eel", powers=[("Shriek", 70)], moves=[{"id": "CRASH", "name": "CRASH", "damage": 16, "intents": ["SingleAttack"]},
    {**gives("TERROR_MOVE", "Vulnerable", 99, "player"), "name": "TERROR", "intents": ["Debuff"]}],
    order={"initial": "CRASH", "states": {"CRASH": {"type": "move", "next": "CRASH"}, "STUN_MOVE": {"type": "move", "next": "TERROR_MOVE"},
                                          "TERROR_MOVE": {"type": "move", "next": "CRASH"}}})
fs = Foresight(lambda n: TERROR)
said = [fs.look(t, [Seen("Terror Eel", 140, hp, dmg, stunned=t == 2 and not dmg)], 50, 0) for t, hp, dmg in
        ((1, 140, 16), (2, 85, 16), (2, 61, 0), (3, 61, 9), (3, 55, 9), (4, 55, 33))]
check("after the stunned turn the number near the eel is no attack; the turn after it is",
      [[(d.damage, d.move, d.source) for d in x.values()] for x in said], [[], [], [], [(0, "TERROR", "stun")], [(0, "TERROR", "stun")], []])
fs = Foresight(lambda n: TERROR)
for t, dmg, more in ((1, 16, 0), (2, 33, 6), (3, 16, 0)):
    fs.look(t, [Seen("Terror Eel", 140, 90, dmg, strength=more)], 50, 0)
check("33 is 16 with Vigor 6 on a Vulnerable player: the order of moves is kept", fs.states(0), {"CRASH"})
c = fight([], foe(61, 0), turn=3)
c.enemies[0].after_stun = "TERROR"
check("and the question says so", "do not block it. From next turn on you are Vulnerable" in "\n".join(brain._enemy_lines(c, ["Terror Eel"])), True)
f = la.Foe(EEL, 156, 250, "HIT")
f.stun = 150
w = world(f)
w.hurt(f, 6)
check("turns ahead: stunned", (w.attack(f), f.state), ((0, 1), "STUN_MOVE"))

# ---------- Minion: they leave with their leader
c = fight([strike(), defend(), defend(), defend()], foe(6), foe(59, 12, x=0.8, Minion=1), foe(59, 12, x=0.9, Minion=1))
check("killing the leader wins", ("Strike" in played(c), "take 0" in plan_turn(c).why), (True, True))
w = world(la.Foe(None, 0, 190), la.Foe(monster("m", [("Minion", 1)]), 59, 59))
check("turns ahead: over when only minions are left", w.over, True)
check("minions alone (the leader was not read) are a fight", world(la.Foe(monster("m", [("Minion", 1)]), 59, 59)).over, False)

# ---------- Crab Rage
c = fight([strike(), strike(), strike()], foe(6, Crab_Rage=1), foe(180, x=0.8, Crab_Rage=1))
p = plan_turn(c)
check("the killing hit comes last", [a.target for a in p.actions], [1, 1, 0])
crab = monster("crab", [("Crab Rage", 1)])
a, b = la.Foe(crab, 6, 200), la.Foe(crab, 180, 200)
w = world(a, b)
w.hurt(a, 6)
check("turns ahead: the other one gains Strength and block", (b.strength, b.block), (6, 99))

# ---------- Slow
c = fight([bludgeon(), anger(), anger()], foe(200, Slow=1))
check("Slow: the big attack last", played(c), ["Anger", "Anger", "Bludgeon"])
w = world(la.Foe(monster("slow", [("Slow", 1)]), 100, 100), draw=())
w.hand, w.energy, w.played = ["Strike"], 3, 5
w.play(0, 0)
check("turns ahead: 50% more after five cards", w.foes[0].hp, 91)

# ---------- Infested
c = fight([strike(), defend()], foe(6, 0, Infested=4))
check("Infested: the kill still counts", "Strike" in played(c), True)
f = la.Foe(monster("host", [("Infested", 4)]), 6, 60)
w = world(f)
w.hurt(f, 6)
check("turns ahead: four more, stunned", (w.over, len(w.foes), {w.attack(x)[0] for x in w.foes[1:]}), (False, 5, {0}))

f = la.Foe(None, 100, 100)
f.slippery = 2
check("Slippery left counts as HP still to take", la._owed([f]), 100 + 2 * la.SLIP_HP)

# ---------- Slippery, Hard to Kill, Hardened Shell on later turns
deck = [type("D", (), {"name": "Strike", "kind": "Attack", "text": "Deal 6 damage."})()] * 5


def hit_three_times(hp=100, **statuses):
    f = la.from_screen(fight([strike(), strike(), strike()], foe(hp, **statuses)), deck, [set()], [""], random.Random(1))
    for _ in range(3):
        f.play(0, 0)
    return hp - f.foes[0].hp


check("Slippery 2: two hits of 1, then 6", hit_three_times(Slippery=2), 8)
check("Hard to Kill 4", hit_three_times(Hard_to_Kill=4), 12)
check("Hardened Shell 10", hit_three_times(Hardened_Shell=10), 10)
check("Hardened Shell used up", hit_three_times(Hardened_Shell=0), 0)

# ---------- found online (wiki, December 2026): six escapes, Plow takes the Strength, the crabs hit from behind
PITS = monster("pits", moves=[gives("A", "Sandpit", 4, "self"), {"id": "B", "damage": 1, "intents": ["SingleAttack"]}],
               order={"initial": "A", "states": {"A": {"type": "move", "next": "B"}, "B": {"type": "move", "next": "B"}}})
w = world(la.Foe(PITS, 300, 300, "A"))
w.end_turn()
check("turns ahead: three escapes in each pile", (w.sandpit, sum(n == la.ESCAPE for n in w.hand + w.draw + w.discard)), (4, 6))
f = la.Foe(EEL, 156, 250, "HIT")
f.stun, f.plow, f.strength = 150, True, 6
world(f).hurt(f, 6)
check("Plow: the stun takes its Strength", f.strength, 0)


def crabs(facing, cards):
    c = fight(cards, foe(150, 30, Back_Attack=1), foe(150, 6, x=0.9, Back_Attack=1))
    c.facing = facing
    return c


c = crabs(1, [strike(), defend(), defend()])  # the big attack comes from behind: 30 with its 50%
check("turn to the one with the big attack", [a.target for a in plan_turn(c).actions if a.target is not None], [0])
check("its attack is then a third less, the other's half more", "take 19" in plan_turn(c).why, True)
check("not known which way: still the big one", [a.target for a in plan_turn(crabs(None, [strike(), defend(), defend()])).actions
                                                if a.target is not None], [0])
check("the last card turns the player to the bigger attack, on either side", [
    [a.target for a in plan_turn(c).actions if a.target is not None][-1]
    for big in (0, 1) for facing in (None, 0, 1)
    for c in [fight([strike(), strike(), strike()], *(foe(h, 30 if i == big else 8, x=x, Back_Attack=1, Crab_Rage=1)
                                                      for i, (h, x) in enumerate(((150, 0.18), (150, 0.82)))))]
    if not setattr(c, "facing", facing)], [0, 0, 0, 1, 1, 1])
c = crabs(1, [strike(), strike(), defend()])
best = plan_turn(c)
away = {"plan": [{"card": "Strike", "target": 1}, {"card": "Strike", "target": 2}]}
back = {"plan": [{"card": "Strike", "target": 2}, {"card": "Strike", "target": 1}]}
check("Qwen4's plan that ends facing the small attack is sent back once, the other way round is taken",
      [brain._fight_answer(c, p, best, n, [])[0] is None for p, n in ((away, 0), (away, 1), (back, 0))], [True, False, False])
CLAW = monster("claw", [("Back Attack", 1)], [{"id": "HIT", "damage": 10, "intents": ["SingleAttack"]}],
               {"initial": "HIT", "states": {"HIT": {"type": "move", "next": "HIT"}}})
a, b = la.Foe(CLAW, 100, 100, "HIT"), la.Foe(CLAW, 100, 100, "HIT")
w = world(a, b)
w.hand, w.energy = ["Strike", "Strike"], 3
w.play(0, 0)
check("turns ahead: 50% more from behind", (w.attack(a)[0], w.attack(b)[0]), (10, 15))
v = w.fork(random.Random(2))
v.play(0, 1)
check("and the other way round after the next card", (v.attack(v.foes[0])[0], v.attack(v.foes[1])[0], w.facing is a), (15, 10, True))
w.hurt(a, 100)
w.face(None)
check("alone, it is in front", w.attack(b)[0], 10)
tw = TurnWatch()
c = fight([], foe(100), foe(100, x=0.9))
tw.traits(c, [CLAW, CLAW]); tw.look(c)
before = c.facing
tw.aimed(c, 1); tw.look(c)
check("the last enemy aimed at is remembered", (before, c.facing), (None, 1))
start = TurnWatch()
one = fight([], foe(209, 18, x=0.18), foe(199, 3, x=0.82), turn=1)
start.traits(one, [CLAW, CLAW]); start.look(one)
check("the fight starts facing right", one.facing, 1)
rage = TurnWatch()
both = fight([], foe(100, x=0.18, Crab_Rage=1), foe(100, x=0.82, Crab_Rage=1))
rage.rage_left(both)
both.enemies[1].hp = 0
rage.rage_left(both)
check("the last crab has its Strength, also when the icon was not read", both.enemies[0].statuses.get("Strength"), 6)
c.enemies[1].hp = 0
tw.look(c)
check("the last one alive is in front", c.facing, 0)

# ---------- cards that take Strength for a turn, and Normality
mangle = card("Mangle", 3, "Deal 15 damage. Enemy loses 10 Strength this turn.", "Attack")
check("Mangle", (mangle.effects.saps, mangle.effects.needs_target), (10, True))
check("it counts as less damage taken", "take 6" in plan_turn(fight([mangle], foe(100, 8), foe(90, 6, x=0.9))).why, True)
normality = card("Normality", None, "You cannot play more than 3 cards this turn.", "Curse")
check("Normality in hand: three cards", len(played(fight([anger()] * 5 + [normality], foe(200)))), 3)

# ---------- events and potions
from stsbot.events import curses_in, hidden, option_value
from stsbot.potions import from_tooltip, make_potion, potion_value

check("curses the list lacked", [option_value(f"Heal 5 HP. Add {n} to your Deck.", 80, 80)[0] for n in ("Guilty", "Bad Luck")], [-6, -6])
check("named ones are found", curses_in("Large chest: Gain 300 Gold. Receive Greed."), ["Greed"])
check("a title as read", (hidden("Punch 0ff"), "TWO" in hidden("PUNCH OFF!"), hidden("Doll Room")), ("", True, ""))
text = brain.event_prompt("Dense Vegetation", "", [("Rest", "Heal 24 HP."), ("Go", "Receive Clumsy.")],
                          type("D", (), {"cards": []})(), 5, "flexible", 60, 80, 0)
check("Qwen4 reads both", ("Wrigglers" in text, "The curse Clumsy:" in text), (True, True))


def worth(text, incoming=30, block=5, hp=30):
    return potion_value(make_potion(0, "P", text), incoming, block, hp, 80, 2, 100)


check("Heal 20% of 80", worth("Heal 20% of your Max HP."), 16 * 1.2)
check("lasting Strength is worth more than Flex", worth("Gain 2 Strength.") > worth(
    "Gain 5 Strength. At the end of your turn, lose 5 Strength."), True)
check("potions with no value before", [t for t in (
    "ALL enemies lose 7 Strength this turn.", "Triple your Block.", "Gain 7 Plating.", "Gain 5 Regen.", "Gain 3 Thorns.",
    "The enemy loses 9 HP at the end of each of its turns.", "The enemy's attacks deal 30% less damage for the next 4 turns.",
    "Gain 2 Dexterity.", "Your next Attack deals triple damage.", "Gain 1 Buffer.") if worth(t) < 3], [])
foul = make_potion(0, "Foul Potion", "Deal 12 damage to ALL players and enemies.")
check("Foul Potion hits everyone", (foul.effects.all_enemies, foul.effects.self_loss, worth(foul.text, hp=12) < 0), (True, 12, True))
check("Shackling Potion: name and effect", from_tooltip(0, "Shackling Potion ALL enemies lose 7 Strength this turn.").name,
      "Shackling Potion")

# ---------- Powers pay off over a long fight (run 16, turn 1 against Soul Nexus: Demon Form was left out)
DEMON = "At the start of your turn, gain 4 Strength."


def nexus(block, hp=225):
    c = fight([card("Pommel Strike", 1, "Deal 9 damage. Draw 1 card.", "Attack"), card("Defend+", 1, "Gain 8 Block.", "Skill"),
               card("Demon Form", 3, DEMON, "Power"), defend()], foe(hp, 29), turn=1)
    c.block = block
    return c


def best_turn(c):
    options = []
    plan_turn(c, options)
    deck = [NS(name=h.name, kind=h.effects.kind, text=h.effects.text) for h in c.hand + [strike(), strike(), strike(), defend(), defend()]]
    return la.ranked(c, options, deck, [set()], [""], 1)


def first(c):
    return [c.hand[a.card].name for a in best_turn(c)[0].actions]


check("32 block against 29: Demon Form", first(nexus(32)), ["Demon Form"])
check("without block it is not forced", "Demon Form" in first(nexus(0)), False)
check("a fight nearly over: no Demon Form", "Demon Form" in first(nexus(32, hp=9)), False)
c = nexus(32)
top = best_turn(c)[0]
check("Qwen4 is asked again about a plan without it", "leaves out Demon Form" in brain._power_left_out(c, [{"card": "Pommel Strike", "target": 1}], top), True)
check("not about a plan with it", brain._power_left_out(c, [{"card": "Demon Form"}], top), "")
c.turn = 6
check("not late in a fight", brain._power_left_out(c, [{"card": "Pommel Strike", "target": 1}], top), "")
f = la.from_screen(nexus(32), [], [set()], [""], random.Random(1))
check("the number on screen counts, not the card file's", f.rules["Demon Form"].powers, (("strength", 4),))

# ---------- Wither (Aeonglass, run 16): never seen in hand, and the last blow
WITHER = "Unplayable. At the end of your turn, if this is in your Hand, take 9 damage."


def wither(): return card("Wither+2", None, WITHER, "Status")


c = fight([wither(), wither(), defend()], foe(43), hp=2, energy=1)
check("two Wither+2 against one Defend: deadly", hp_cost(plan_turn(c)), 13)
ash = make_potion(0, "Ashwater", "Exhaust any number of cards in your Hand.")
got = choose_potion([make_potion(1, "Fire Potion", "Deal 20 damage."), ash], "emergency", 0, 5, 2, 80, [43], 18)
check("Ashwater takes them out", got.potion.name, "Ashwater")
check("nothing to take out: not Ashwater", choose_potion([ash], "boss", 20, 5, 40, 80, [43], 0).potion, None)
f = la.Fight({"Wither+2": la.CardRule(wither().effects, None)}, [la.Foe(None, 60, 60)], random.Random(1), 50, 80, [])
f.block, f.hand = 5, ["Wither+2", "Wither+2"]
f.end_turn()
check("played on: 18 less 5 block", f.hp, 37)
L = [Line(t, (int(x * 1000), int(y * 1000), 2, 2), 1.0) for t, x, y in (
    ("50/80", 0.1, 0.03), ("3/3", 0.1, 0.8), ("Turn 9", 0.9, 0.8), ("Wither+2", 0.4, 0.82), ("Defend", 0.5, 0.82))]
check("its name is read", [h.name for h in read_combat(L, 1000, 1000).hand], ["Wither+2", "Defend"])
check("each step keeps its own name", cx.proper_name("Wither+2"), "Wither+2")

b = Bot.__new__(Bot)
b.name_cache, b.last_room = {(0.7, 512): "No Such Monster"}, ""
kinds = []
for hp in (512, 90):
    c = fight([strike()], foe(hp))
    c.enemies[0].max_hp = hp
    kinds.append(b.fight_kind(c))
check("an unknown enemy with a boss's HP is a boss: potions count", kinds, ["boss", "normal"])

# ---------- what Qwen4 reads
if cx.available():
    text = brain.fight_prompt(fight([strike()], foe(60, 13, **{"Paper Cuts": 2}), statuses={"Tangled": 1}), [], ["Scroll of Biting"], [])
    check("the game's text for a power without advice", "Paper Cuts: Whenever" in text, True)
    check("and for what is on the player", "Your status Tangled:" in text, True)
    text = brain.fight_prompt(fight([strike()], foe(60, 13, Minion=1), foe(100, x=0.8)), [], ["Kin Follower", "Kin Priest"], [])
    check("advice for a minion", "MINION: it leaves" in text, True)

# Enthralled takes 2 energy in every turn that draws it
for energy, left in ((4, 2), (1, 0)):
    f = la.Fight({"Strike": la.CardRule(effects_for("Strike", "Deal 6 damage.", "Attack"), 1),
                  "Enthralled": la.CardRule(parse("", "Curse"), 2)},
                 [la.Foe(None, 60, 60)], random.Random(1), 50, 80, ["Strike"] * 4 + ["Enthralled"], energy)
    f.start_turn()
    check(f"Enthralled drawn with {energy} energy", (f.energy, "Enthralled" in f.hand), (left, energy < 2))

# ---------- a Power early in a long fight: always compared, and always shown with its price (runs 8 and 11, 2026-12-30)
form = card("Demon Form", 3, "At the start of your turn, gain 2 Strength.", "Power")
twin = lambda: card("Twin Strike", 1, "Deal 7 damage twice.", "Attack")
hand = [form, card("Breakthrough+", 1, "Lose 1 HP. Deal 15 damage to ALL enemies.", "Attack"), twin(), twin(), card("Rampage+", 1, "Deal 12 damage.", "Attack")]


def compared(turn):
    c = fight(hand, foe(183, 6, 2), foe(165, x=0.85), turn=turn, hp=37)
    options = []
    plan_turn(c, options=options)
    return c, la.choices(c, options)


has_form = lambda c, plans: any(c.hand[a.card].name == "Demon Form" for p in plans for a in p.actions)
check("Demon Form is compared on turn 3, not on turn 6", [has_form(*compared(t)) for t in (3, 6)], [True, False])
c, plans = compared(3)
plans.sort(key=lambda p: has_form(c, [p]))
plans = plans[:3] + plans[1:]  # it ranks behind the first four
asked = brain.fight_prompt(c, plans, ["A", "B"], [])
check("and shown behind the first four", (len(plans) > 4, "\n5. Demon Form" in asked or "\n6. Demon Form" in asked), (True, True))

print(f"test_mechanics: {passed} passed, {failed} failed")
