"""The turn number, Tender and the relics that double block (run: python -m tests.test_turnwatch)."""

import random

from stsbot import brain, context as cx, lookahead as la
from stsbot.brain import fight_prompt
from stsbot.cards import effects_for, parse
from stsbot.draft import DeckCard
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy
from stsbot.status import name_from_tooltip
from stsbot.turnwatch import TurnWatch

passed = failed = 0
LEGION = ["Pael's Legion"]


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def card(name, cost, text, kind):
    return Card(name, cost, 0.4, 0.82, effects_for(name, text, kind))


def fight(turn=2, cards=(), foe=60, damage=0, hits=1, energy=3, **more):
    return Combat(60, 80, 0, energy, 3, turn, list(cards), [Enemy(foe, 121, 0.7, 0.7, damage, hits)], **more)


def names(c, p):
    return [c.hand[a.card].name for a in p.actions]


def strike(): return card("Strike", 1, "Deal 6 damage.", "Attack")
def defend(block=5): return card("Defend", 1, f"Gain {block} Block.", "Skill")
def shrug(block=8): return card("Shrug It Off", 1, f"Gain {block} Block. Draw 1 card.", "Skill")
def inflame(): return card("Inflame", 1, "Gain 2 Strength.", "Power")
def ricochet(): return card("Ricochet+", 2, "Deal 4 damage to a random enemy 5 times.", "Attack")


# ---------- debuffs on an enemy whose icons are not read
def debuffed(*steps, artifact=0):
    """Steps: (turn, Vulnerable as read), or a card that is played. Returns the Vulnerable counted on at each look."""
    w, out, c = TurnWatch(), [], None
    for s in steps:
        if isinstance(s, tuple):
            c = fight(s[0])
            c.enemies[0].statuses.update({k: n for k, n in (("Vulnerable", s[1]), ("Artifact", artifact)) if n})
            w.traits(c, [None])
            out.append(c.enemies[0].statuses.get("Vulnerable", 0))
        else:
            w.aimed(c, 0, s.effects)
    return out


def bash(): return card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")


check("Bash, and the icon is never read", debuffed((1, 0), bash(), (1, 0), (2, 0), (3, 0)), [0, 2, 1, 0])
check("a second Bash adds to it", debuffed((1, 0), bash(), (2, 0), bash(), (2, 0), (3, 0)), [0, 1, 3, 2])
check("what is read counts, and is counted on from there", debuffed((1, 0), bash(), (1, 3), (2, 0), (4, 0)), [0, 3, 2, 0])
check("Artifact swallows it", debuffed((1, 0), bash(), (1, 0), artifact=1), [0, 0])

# ---------- the player's own block
def shield(*steps):
    """Steps: a number is a look at the screen, a card is played. Returns the block the bot then counts on."""
    w, out, c, energy = TurnWatch(), [], None, 9
    for s in steps:
        if isinstance(s, int):
            c = fight(2, energy=energy)
            c.block = s
            w.see(c)
            out.append(w.own_block(c) or c.block)
            if out[-1] == "counted":
                out[-1] = c.block, "counted"
        else:
            foe = fight(2, [s], energy=energy)
            energy -= falls
            foe.enemies[0].statuses.update(thorny)
            w.played(foe, 0)
    return out


thorny, falls = {}, 1
check("far less than counted, and no digit of it: counted", shield(8, shrug(), 2, 2), [8, "again", (16, "counted")])
check("block read right", shield(0, defend(), 5, shrug(), 13, strike(), 13), [0, 5, 13, 13])
check("read as 0: looked at again, and it was there", shield(0, defend(), 0, 5), [0, "again", 5])
check("still 0: counted, and on from there", shield(0, defend(), 0, 0, shrug(), 3, 3), [0, "again", (5, "counted"), "again", (13, "counted")])
check("lost after an attack", shield(8, strike(), 0, 8), [8, "again", 8])
check("a number that is no lost digit stands", shield(0, shrug(), 6), [0, 6])
check("more than counted (a relic, Unmovable)", shield(0, defend(), 10, strike(), 10), [0, 10, 10])
def rage(): return card("Rage", 0, "Whenever you play an Attack this turn, gain 3 Block.", "Skill")


check("Rage: 3 more for each Attack, none for the Rage itself (run 21: 28 on screen, 13 counted)",
      shield(13, rage(), 13, strike(), strike(), strike(), strike(), strike(), 0, 0), [13, 13, "again", (28, "counted")])
check("Rage and a card that gives block too",
      shield(5, rage(), card("Iron Wave", 1, "Gain 5 Block. Deal 5 damage.", "Attack"), 0, 0), [5, "again", (13, "counted")])
check("no Block from Rage for a Skill", shield(5, rage(), defend(), 0, 0), [5, "again", (10, "counted")])
falls = 0
check("the energy did not fall: the card was not played (run 14)", shield(0, defend(), 0, 0, defend(), 0, 0), [0, "again", 0, "again", 0])
falls = 1
thorny = {"Thorns": 3}
check("Thorns takes block away", shield(3, strike(), 0), [3, 0])
w = TurnWatch()
for n, b in ((1, 8), (2, 0)):
    c = fight(n, [strike()] * n)
    c.block = b
    w.see(c)
    got = w.own_block(c)
    w.end_turn(c)
check("a new turn starts without block", got, "")


# ---------- Sloth: its icon counts the cards played
def sloth(chosen, *icons):
    """Cards the bot thinks it can still play at each look: icons are the numbers shown after 0, 1, 2 ... cards."""
    w, out = TurnWatch(), []
    w.chosen = chosen
    for played, n in enumerate(icons):
        c = fight(3, played=played)
        c.statuses = {"Sloth": n} if n else {}
        w.remember_sloth(c)
        out.append(c.plays_left)
    return out


check("run 11: Sloth 1 after the first card leaves two", sloth("", 0, 1, 2, 3), [99, 2, 1, 0])
check("known from the choice", sloth("Sloth", 0, 0), [3, 2])
check("another curse", sloth("Mind Rot", 0, 0), [99, 99])


# ---------- Reattach: dead parts are counted
SEGMENT = {"starting_powers": [{"power": "Reattach", "amount": 25}]}
w, down = TurnWatch(), []
for turn, alive in ((1, 3), (1, 2), (2, 2), (2, 1), (2, 2)):
    c = fight(turn)
    c.enemies = [Enemy(40, 42, 0.5 + 0.15 * i, 0.7) for i in range(alive)]
    w.reattach(c, [SEGMENT] * alive)
    down.append(c.down)
check("a look that misses a part does not change when the dead one is back", (down[1], down[2], down[4]), ([2], [1], [1]))
c = fight(1)
c.enemies = [Enemy(40, 140, 0.6, 0.7, statuses={"Reattach": 4})]
TurnWatch().reattach(c, [{"starting_powers": []}])
check("run 14: an icon misread as Reattach on another enemy", c.enemies[0].statuses, {})


# ---------- Skittish and Smoggy (run 15)
GARDENER = {"starting_powers": [{"power": "Skittish", "amount": 6}]}
FOG = {"state_machine": {"initial": "GAS"}, "moves": [{"id": "GAS", "effects": [
    {"type": "apply_power", "power": "Smoggy", "amount": 1, "target": "player"}]}]}
w, seen = TurnWatch(), []
for turn, hp, block in ((1, 31, 0), (1, 25, 6), (1, 25, 0), (2, 25, 0), (2, 25, 6), (3, 25, 0)):
    c = fight(turn, foe=hp)
    c.enemies[0].block = block
    w.skittish(c, [GARDENER])
    seen.append(c.enemies[0].statuses["Skittish"])
check("the block still to come: gone after the first hit, back next turn", seen, [6, 0, 0, 6, 0, 6])


def gardeners(n, *cards, energy=3):
    c = fight(2, cards, energy=energy)
    c.enemies = [Enemy(31, 31, 0.5 + 0.1 * i, 0.7, statuses={"Skittish": 6}) for i in range(n)]
    return c


p = plan_turn(gardeners(1, strike(), strike(), strike()))
check("three Strikes on one: 6, 0, 6", p.why.split(",")[0], "deal 12")
p = plan_turn(gardeners(3, strike(), strike(), strike()))
check("spread over three", (p.why.split(",")[0], len({a.target for a in p.actions})), ("deal 18", 3))
twin = card("Twin Strike", 1, "Deal 5 damage twice.", "Attack")
check("all hits of one card count, the next card meets the block", [plan_turn(gardeners(1, *x)).why.split(",")[0] for x in (
    [twin], [twin, twin], [twin, strike()])], ["deal 10", "deal 14", "deal 10"])
check("told to Qwen4", "SKITTISH: after the first card" in fight_prompt(gardeners(1, strike()), [], ["Phantasmal Gardener"], []), True)
sim = la.Fight({"Strike": la.CardRule(strike().effects, 1)}, [la.Foe(None, 31, 31)], random.Random(1), 60, 80, [])
sim.foes[0].skittish = sim.foes[0].calm = 6
sim.hand = ["Strike"] * 3
sim.play(0, 0), sim.play(0, 0)
first_turn = sim.foes[0].hp, sim.foes[0].block, sim.view().enemies[0].statuses.get("Skittish", 0)
sim.end_turn()
check("played on: 31 to 25, then only block; ready again next turn", (first_turn, sim.foes[0].block, sim.foes[0].calm), ((25, 0, 0), 0, 6))

w = TurnWatch()
c = fight(1, [defend(), defend(), strike()], damage=20)
w.remember_smoggy(c, [FOG])
check("not before its first move", c.skills_left, 99)
c = fight(2, [defend(), defend(), strike()], damage=20)
w.remember_smoggy(c, [FOG])
check("one Skill a turn", (c.skills_left, sorted(names(c, plan_turn(c)))), (1, ["Defend", "Strike"]))
c.skills = 1
check("and none after it", (names(c, plan_turn(c)), brain._match_card("Defend", c, 3), brain._match_card("Strike", c, 3)), (["Strike"], None, 2))

# the plan's targets when an enemy is not read or has fallen
row = [(0.5, 30), (0.6, 28), (0.7, 31)]
c = fight(2)
c.enemies = [Enemy(28, 28, 0.6, 0.7), Enemy(20, 31, 0.71, 0.7)]
check("run 15: the same enemy, under its new number", [brain.moved_target(s, row, c) for s in (
    ("Anger", 1), ("Anger", 2), ("Anger", 0), ("Defend", None), brain.PotionStep("Fire Potion", 2))],
      [("Anger", 0), ("Anger", 1), None, ("Defend", None), brain.PotionStep("Fire Potion", 1)])


# ---------- cards that are not played (runs 14 and 16)
def still(*energies):
    """Strike is played after each look; the energy read at each look."""
    w, out = TurnWatch(), []
    for n in energies:
        c = fight(2, [strike()], energy=n)
        w.see(c)
        out.append(w.stands_still(c))
        w.stands_still(c)  # a second look at the same card does not count
        w.played(c, 0)
    return out


check("three in a row", (still(3, 3, 3, 3), still(3, 2, 2, 1), still(3, 3, 3, 2)),
      ([False, False, False, True], [False] * 4, [False] * 4))


# ---------- the turn number
def turns(reads):
    """The turns the bot counts when it ends each turn and the screen shows these numbers."""
    w, out = TurnWatch(), []
    for i, n in enumerate(reads):
        c = fight(n, [strike()] * (1 + i % 2))
        w.see(c)
        out.append(c.turn)
        c.energy = 0
        w.end_turn(c)
    return out


check("numbers read right", turns([1, 2, 3, 4]), [1, 2, 3, 4])
check("run 5: read as 1, 2, 5, 9, 4", turns([1, 2, 5, 9, 4]), [1, 2, 3, 4, 5])
check("the same number twice", turns([1, 2, 2, 4]), [1, 2, 3, 4])
check("a first number read wrong is put right later", turns([7, 2, 3, 4])[-1], 4)
w, c = TurnWatch(), fight(2, [strike()])
w.see(c)
check("the same turn", (w.see(fight(9, [strike()])), w.turn), (9, 2))
w.end_turn(c)
check("End Turn was clicked and nothing happened yet", (w.see(fight(2, [strike()])), w.turn), (None, 2))

# ---------- Tender
check("Tender's tooltip is not Dexterity",
      name_from_tooltip("Tender Whenever you play a card, lose 1 Strength and 1 Dexterity this turn."), "Tender")
hand = [inflame(), ricochet(), defend(), strike()]
c = fight(4, hand, 28, 17)
check("without Tender Inflame and Ricochet+ kill", names(c, plan_turn(c)), ["Inflame", "Ricochet+"])
c = fight(4, hand, 28, 17, tender=True)
check("with Tender they do not, as in run 5", "kill 0" in plan_turn(c).why, True)
c = fight(4, [strike(), defend()], 60, 5, energy=2, tender=True)
check("block comes first when it is needed in full", names(c, plan_turn(c)), ["Defend", "Strike"])

GOOP = {"name": "Test Killer", "moves": [{"id": "GOOP", "effects": [{"type": "apply_power", "power": "Tender",
        "amount": 1, "target": "player"}]}, {"id": "BITE", "effects": []}],
        "state_machine": {"initial": "GOOP", "states": {}}}
w = TurnWatch()
for turn, want in ((1, False), (2, True)):
    c = fight(turn, [strike()])
    w.see(c)
    w.mark(c, [GOOP], [0])
    check(f"Tender on turn {turn} is known from the monster", c.tender, want)
    w.end_turn(fight(turn, [], energy=0))
c = fight(3, [strike(), strike()])
w.see(c)
w.played(c, 0)
c = fight(3, [strike()], energy=2)
w.see(c)
w.mark(c, [GOOP], [0])
check("the cards played are counted", c.statuses["Tender"], 1)
check("Qwen4 is told what Tender does", "TENDER: each card" in fight_prompt(c, [], ["Test Killer"], []), True)

rules = {n: la.CardRule(x.effects, 1) for n, x in (("Strike", strike()), ("Defend", defend()))}
f = la.Fight(rules, [la.Foe(None, 60, 60)], random.Random(1), 60, 80, ["Strike"] * 5)
f.tender, f.hand = True, ["Defend", "Defend", "Strike"]
f.play(0, None)
f.play(0, None)
f.play(0, 0)
check("played on: 5 and 4 block, 4 damage", (f.block, f.foes[0].hp), (9, 56))
f.end_turn()
check("it is over with the turn", (f.strength, f.dexterity), (0, 0))

# ---------- Pael's Legion
w = TurnWatch()


def with_legion(turn, *cards, bases=(5, 8), relics=LEGION):
    c = fight(turn, cards, 60, 28)
    w.see(c)
    c.double_in, c.double_every = w.doubles_in(relics)
    w.mark(c, [None], list(bases))
    return c


c = with_legion(1, defend(10), shrug(16))
check("awake: the cards' own block", [x.effects.block for x in c.hand], [5, 8])
check("only the first one counts double: 16 + 5", plan_turn(c).block_after, 21)
check("the bigger one is played first", names(c, plan_turn(c))[0], "Shrug It Off")
check("Qwen4 is told", "FIRST block card" in fight_prompt(c, [], ["Ogre"], []), True)
w.played(c, 1)
c = with_legion(1, defend())
check("asleep: nothing is doubled or halved", (c.double_in, c.hand[0].effects.block), (2, 5))
for turn, want in ((2, 1), (3, 0)):
    w.end_turn(fight(turn - 1, [], energy=0))
    check(f"turn {turn}", with_legion(turn, defend(10 if turn == 3 else 5)).double_in, want)
w = TurnWatch()
c = with_legion(3, defend())
check("the cards show that it is asleep", (c.double_in, c.hand[0].effects.block), (1, 5))
w = TurnWatch()
c = with_legion(1, defend(10))
w.played(c, 0)
w.end_turn(fight(1, [], energy=0))
c = with_legion(2, defend(10))
check("the cards show that it is awake after all", (c.double_in, c.hand[0].effects.block), (0, 5))
w = TurnWatch()
c = with_legion(1, Card("Defend", 1, 0.4, 0.82, effects_for("Defend", "", "")))
check("a text from the starter list is not halved", (c.double_in, c.hand[0].effects.block), (0, 5))
w = TurnWatch()
c = with_legion(1, defend(10), relics=["Vambrace"])
w.played(c, 0)
check("Vambrace works once", with_legion(1, defend(), relics=["Vambrace"]).double_in, None)
check("no such relic", with_legion(1, defend(), relics=[]).double_in, None)

f = la.Fight(rules, [la.Foe(None, 60, 60)], random.Random(1), 60, 80, ["Defend"] * 5)
f.double_in, f.double_every, f.hand = 0, 2, ["Defend", "Defend"]
f.play(0, None)
f.play(0, None)
check("played on: 10 + 5", (f.block, f.double_in), (15, 2))
for _ in range(2):
    f.end_turn()
check("awake again two turns later", f.double_in, 0)

w, cruel = TurnWatch(), card("Cruelty", 1, "Vulnerable enemies take an additional 25% damage.", "Power")
w.played(fight(3, [cruel]), 0)
looks = [fight(3), fight(3, statuses={"Cruelty": 50}), fight(4)]
for x in looks:
    w.keep_icons(x)
check("a Power just played counts before its icon is there", [x.statuses.get("Cruelty") for x in looks[:2]], [25, 50])

looks = [fight(3, statuses={"Demon Form": n}) for n in (3, 93, 6, 90)]
for x in looks:
    w.keep_icons(x)
check("Demon Form 93 is 3 (Mecha Knight, 2026-12-29)", [x.statuses["Demon Form"] for x in looks], [3, 3, 6, 6])

def own(*looks):
    watch, seen = TurnWatch(), [fight(t, statuses={name: n}) for t, name, n in looks]
    for x in seen:
        watch.keep_icons(x)
    return [x.statuses.get(name) for x, (_, name, _) in zip(seen, looks)]


check("Strength 12 does not become 1 within a turn, but may in the next, and may fall to 9", own(
    (5, "Strength", 12), (5, "Strength", 1), (5, "Strength", 14), (5, "Strength", 9), (6, "Strength", 1)), [12, 12, 14, 9, 1])
check("Dexterity -62 is a misreading, -2 is not", own((2, "Dexterity", 2), (2, "Dexterity", -62), (3, "Dexterity", -62), (3, "Dexterity", -2)),
      [2, 2, None, -2])

KEY = " Strength Increases attack damage by 3."  # the word is explained beside it
check("Strength for a turn is not Strength", [name_from_tooltip(t) for t in (
    "Reptile Trinket Gain 3 Strength until the end of this turn." + KEY, "Lose Strength until the end of this turn." + KEY,
    "Flex Potion Gain 5 Strength until the end of this turn." + KEY, KEY)],
      ["Temporary Strength", "Temporary Strength Down", "Flex Potion", "Strength"])

# Vambrace as well: the same card is doubled twice (run 16: 32 block, read as 2, and Demon Form was left out)
BOTH = [*LEGION, "Vambrace"]
w = TurnWatch()
c = with_legion(1, defend(32), bases=(8,), relics=BOTH)
w.own_block(c)
check("both relics: the card's own block", (c.hand[0].effects.block, c.double_by), (8, 4))
check("both relics: planned as 32", plan_turn(c).block_after, 32)
f = la.Fight({**rules, "Defend": la.CardRule(c.hand[0].effects, 1)}, [la.Foe(None, 60, 60)], random.Random(1), 60, 80, [])
f.double_in, f.double_every, f.double_by, f.hand = 0, 2, 4, ["Defend", "Defend"]
f.play(0, None)
f.play(0, None)
check("both relics, played on: 32 + 8", (f.block, f.double_by), (40, 2))
w.played(c, 0)
c = fight(1, [strike()], 60, 28, energy=2)
c.block = 2
check("2 on screen is looked at again", w.own_block(c), "again")
check("and is 32 by counting", (w.own_block(c), c.block), ("counted", 32))
c.double_in, c.double_every = w.doubles_in(BOTH)
check("then the legion sleeps", (c.double_in, w.both), (2, False))

# ---------- Unmovable (run 8)
def unmovable(w, turn, *cards, bases, block=0, **statuses):
    c = fight(turn, cards, 60, 40)
    c.block, c.statuses = block, {"Unmovable": 1, **statuses}
    w.see(c)
    c.double_in, c.double_every = w.doubles_in([])
    w.mark(c, [None], list(bases))
    return c


w = TurnWatch()
c = unmovable(w, 8, defend(5), shrug(16), bases=(5, 8))
check("a text from before and one from after the doubling", [x.effects.block for x in c.hand], [5, 8])
check("the first one counts double: 16 + 5", plan_turn(c).block_after, 21)
w.played(c, 1)
c = unmovable(w, 8, defend(5), bases=(5,), block=16)
check("the second one does not", plan_turn(c).block_after, 21)
w.end_turn(fight(8, [], energy=0))
c = unmovable(w, 9, defend(12), defend(12), bases=(5, 5), Dexterity=1)
check("next turn, with Dexterity: 12 + 6", ([x.effects.block for x in c.hand], plan_turn(c).block_after), ([6, 6], 18))
check("Speed Potion: Defend shows 22", unmovable(TurnWatch(), 4, defend(22), bases=(5,), Dexterity=6).hand[0].effects.block, 11)
c = fight(3, [card("Unmovable", 2, "The first time you gain Block from a card each turn, double the amount gained.", "Power"),
              defend()], 60, 40)
check("Unmovable and then a Defend in one turn", (names(c, plan_turn(c)), plan_turn(c).block_after), (["Unmovable", "Defend"], 10))
f = la.Fight(rules, [la.Foe(None, 60, 60)], random.Random(1), 60, 80, ["Defend"] * 5)
f.powers, f.hand = {"double": 1}, ["Defend", "Defend"]
check("the turns played ahead plan with it", plan_turn(f.view()).block_after, 0)
f.foes[0].shown = (30, 1)
check("and count it once", plan_turn(f.view()).block_after, 15)
f.play(0, None)
check("then no more", (f.block, plan_turn(f.view()).block_after), (10, 15))

# ---------- Replay (run 9): Strike+ with Replay 1 did 9 damage twice and gave Rage's block twice
strike = card("Strike+", 1, "Deal 9 damage. Replay 1.", "Attack")
check("Replay is read", (strike.effects.replay, parse("Add Replay to a card in your Hand.", "Skill").replay,
                         parse("A random card in your Draw Pile gains Replay 2.", "Skill").replay), (1, 0, 0))
c = fight(2, [strike], 128, 9, energy=1)
c.rage, c.block = 3, 5
p = plan_turn(c)
check("damage and Rage's block count twice", ("deal 18" in p.why, p.block_after), (True, 11))
c = fight(2, [card("Twin Strike", 1, "Deal 5 damage twice.", "Attack")], 183, 12, energy=1)
c.rage, c.block = 3, 8
check("Rage counts once for a card that hits twice", plan_turn(c).block_after, 11)
c = fight(2, [card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable. Replay 1.", "Attack")], 90, 0, energy=2)
check("the second play meets Vulnerable: 8 + 12", "deal 20" in plan_turn(c).why, True)
c = fight(2, [defend(), card("Defend+", 1, "Gain 8 Block. Replay 1.", "Skill")], 90, 60)
c.unmovable = True
check("only its first play is doubled: 16 + 8, then 5", plan_turn(c).block_after, 29)
f = la.Fight({"Strike+": la.CardRule(strike.effects, 1, False, False)}, [la.Foe(None, 60, 60)], random.Random(1), 60, 80, [])
f.hand, f.rage = ["Strike+"], 3
f.play(0, 0)
check("the turns played ahead: the same", (f.foes[0].hp, f.block, f.attacks), (42, 6, 2))
c = fight(2, [strike], 128, 9, energy=1)
f = la.from_screen(c, [DeckCard("Strike+", "Attack", "Deal 9 damage.", None)], [set()], [""], random.Random(1))
check("they know it from the hand", f.rules["Strike+"].effects.replay, 1)
check("or from the deck", la.card_rule("Strike+", ("Attack", "Deal 9 damage. Replay 1.")).effects.replay, 1)

# ---------- relics and their fakes
real_data = cx._data
TABLE = {"anchor": {"name": "Anchor", "text": "Start each combat with 10 Block."},
         "anchor?": {"name": "Anchor???", "text": "Start each combat with 4 Block."},
         "vajra": {"name": "Vajra", "text": "Start each combat with 1 Strength."},
         "merchantsrug?": {"name": "The Merchant's Rug???", "text": "Poor imitation. Does nothing."}}
cx._data = lambda: ({}, {}, {}, TABLE, "")
check("the real one, by name", cx.relic("Anchor")["name"], "Anchor")
check("the fake one, by name", cx.relic("Anchor???")["name"], "Anchor???")
check("run 5: the real one's description", cx.relic_in("Anchor Start each combat with 10 Block.")["name"], "Anchor")
check("the ??? was not read", cx.relic_in("Anchor Start each combat with 4 Block.")["name"], "Anchor???")
check("no twin", cx.relic_in("Vajra Start each combat with 1 Strength.")["name"], "Vajra")
check("not in the list", cx.relic_in("Odd Thing Does something new."), None)
check("its line for the LLM", cx.relic_line("Anchor"), "Anchor: Start each combat with 10 Block.")
cx._data = real_data

# ---------- cards that are gone for the fight
w = TurnWatch()
bash = card("Bash+", 2, "Deal 10 damage. Apply 3 Vulnerable.", "Attack")
fire = card("Fiend Fire", 2, "Exhaust your Hand. Deal 7 damage for each card Exhausted. Exhaust.", "Attack")
wind = card("Second Wind", 1, "Exhaust all non-Attack cards in your Hand and gain 5 Block for each card Exhausted.", "Skill")
inflame = card("Inflame", 1, "Gain 2 Strength.", "Power")
w.played(fight(cards=[card("Strike", 1, "Deal 6 damage.", "Attack"), inflame]), 1)
w.played(fight(cards=[card("Strike", 1, "Deal 6 damage.", "Attack"), wind, card("Defend", 1, "Gain 5 Block.", "Skill")]), 1)
w.played(fight(cards=[card("Strike", 1, "Deal 6 damage.", "Attack"), bash]), 0)
deck = [DeckCard(n, "", "", 1) for n in ("Strike", "Strike", "Defend", "Defend+", "Inflame", "Second Wind", "Fiend Fire", "Bash+")]
check("a played Power and exhausted cards are not drawn again", [d.name for d in w.remaining(deck)],
      ["Strike", "Strike", "Defend+", "Second Wind", "Fiend Fire", "Bash+"])
w.played(fight(cards=[card("Strike", 1, "Deal 6 damage.", "Attack"), fire, bash, card("Defend", 1, "Gain 5 Block.", "Skill")]), 1)
check("a hand that was exhausted, one card of it upgraded since", [d.name for d in w.remaining(deck)], ["Strike", "Second Wind"])
check("the deck itself keeps them", len(deck), 8)

check("cards that exhaust themselves: the known ones, and those whose text on screen said so",
      [la.card_rule("Strike", ("Attack", t)).exhausts if cx.available() else e for t, e in
       (("Deal 6 damage.", False), ("Deal 6 damage. Exhaust.", True))], [False, True])

# Run 20, the Queen: Foul Potion takes the player's block too, and her 99 Frail, Weak and Vulnerable are no misreads
from stsbot.potions import make_potion
w = TurnWatch()
c = fight(2, [], 60, 28, energy=2)
c.block = 7
w.see(c)
w.own_block(c)
w.aimed(c, None, make_potion(0, "Foul Potion", "Deal 12 damage to ALL players and enemies.").effects)
c.block = 0
check("Foul Potion has taken the block", (w.own_block(c), c.block, w.hurt), ("", 0, True))
QUEEN = {"name": "Queen", "moves": [{"id": "YOUR_MINE_MOVE", "effects": [
    {"type": "apply_power", "power": p, "amount": 99, "target": "player"} for p in ("Frail", "Weak", "Vulnerable")]}]}
w = TurnWatch()
c = fight(3, [], 60, 28, energy=2)
w.see(c)
check("79 is a misread, and 99 from anyone else", [w.for_good("Frail", 79, [QUEEN]), w.for_good("Frail", 99, [None, {"name": "Nibbit"}]),
                                                 w.for_good("Slippery", 99, [QUEEN]), w.until], [False, False, False, {}])
check("99 from the Queen is right", w.for_good("Frail", 99, [None, QUEEN]), True)
c.statuses["Frail"] = 99
w.mark(c, [QUEEN], [])
check("and the other two came with it", {k: c.statuses.get(k) for k in ("Frail", "Weak", "Vulnerable")}, {"Frail": 99, "Weak": 99, "Vulnerable": 99})
c = fight(5, [], 60, 28, energy=2)
w.mark(c, [QUEEN], [])
check("still there when no icon is read", c.statuses.get("Weak"), 97)

# icons that were not read this time
w = TurnWatch()
c = fight(3, [], 60, 28)
c.statuses.update({"Rupture": 1, "Crimson Mantle": 7, "Strength": 7, "Weak": 2})
w.mark(c, [None], [])
c = fight(3, [], 60, 28)
w.mark(c, [None], [])
check("the same turn: Powers and Strength are still there", c.statuses, {"Rupture": 1, "Crimson Mantle": 7, "Strength": 7})
c = fight(4, [], 60, 28)
c.statuses["Strength"] = 8
w.mark(c, [None], [])
check("the next turn: Powers stay, a new number counts", c.statuses, {"Rupture": 1, "Crimson Mantle": 7, "Strength": 8})
c = fight(5, [], 60, 28)
w.mark(c, [None], [])
check("Strength is not carried into another turn", c.statuses, {"Rupture": 1, "Crimson Mantle": 7})

# the Turret Operator's block of 25, read as 5 (run 20, floor 38)
SHIELD = {"id": "living_shield", "name": "Living Shield", "moves": [], "starting_powers": [{"power": "Rampart", "amount": 25}]}
TURRET = {"id": "turret_operator", "name": "Turret Operator", "moves": []}


def turret(turn, hp, block, vulnerable=0, energy=3):
    c = Combat(80, 118, 0, energy, 3, turn, [], [Enemy(49, 55, 0.6, 0.7), Enemy(hp, 41, 0.8, 0.7)])
    c.enemies[1].block = block
    if vulnerable:
        c.enemies[1].statuses["Vulnerable"] = vulnerable
    return c


def seen_block(w, c, monsters=(SHIELD, TURRET)):
    w.traits(c, list(monsters))
    return c.enemies[1].block


w = TurnWatch()
c = turret(3, 13, 5, vulnerable=1)
check("Rampart gives it 25, not 5", (seen_block(w, c), seen_block(w, c)), (25, 25))
w.aimed(c, 1, parse("Deal 6 damage.", "Attack"))
w.cards = 1
check("16 left after a hit for 9, read as 6", seen_block(w, turret(3, 13, 6)), 16)
check("15 read is believed", seen_block(w, turret(3, 13, 15)), 15)
w.aimed(turret(3, 13, 15), None, parse("Deal 6 damage to ALL enemies X times.", "Attack"), True)
check("an X card for all of them breaks through", seen_block(w, turret(3, 11, 0)), 0)
w.cards = 0
check("the Shield is dead: what is read counts", seen_block(TurnWatch(), turret(4, 11, 5), (None, TURRET)), 5)
w = TurnWatch()
seen_block(w, turret(2, 41, 18), (None, None))
check("any enemy: 18 cannot be 8 if nothing hit it", seen_block(w, turret(2, 41, 8), (None, None)), 18)
check("but it can on the next turn", seen_block(w, turret(3, 41, 8), (None, None)), 8)

w = TurnWatch()
c = turret(5, 345, 0)
w.traits(c, [None, None], 0, [0, 33])
check("block it gave itself, not read (Aeonglass, run 21)", c.enemies[1].block, 33)
c = turret(5, 345, 30)
w.traits(c, [None, None], 0, [0, 33])
check("30 read is believed (Mercury Hourglass)", c.enemies[1].block, 30)
BOT = {"id": "axebot", "name": "Axebot", "moves": [], "hp": {"max": 78, "asc_max": 86}, "starting_powers": [{"power": "Stock", "amount": 2}]}
left = []
for hp in (70, 78, 80, 88, 90, 92):
    c = Combat(80, 118, 0, 3, 3, 3, [], [Enemy(hp, hp, 0.6, 0.7)])
    TurnWatch().traits(c, [BOT])
    left.append(c.enemies[0].statuses.get("Stock"))
check("which Axebot it is, by its HP (run 21: the last had 92)", left, [2, 2, 1, 1, None, None])

# Vantom's Slippery was "?" after the first hit: the HP it has lost tells how much is left (2026-12-29)
VANTOM = {"starting_powers": [{"power": "Slippery", "amount": 8}]}
left = []
for hp, st in ((173, {"Slippery": 8}), (170, {"?": 5}), (167, {}), (170, {"?": 6}), (165, {}), (142, {"?": 2})):
    c = Combat(77, 77, 0, 3, 3, 3, [], [Enemy(hp, 173, 0.7, 0.7, statuses=dict(st))])
    TurnWatch().slippery(c, [VANTOM])
    left.append(c.enemies[0].statuses)
check("Slippery by the HP lost", left, [{"Slippery": 8}, {"Slippery": 5}, {"Slippery": 2}, {"Slippery": 6}, {}, {"?": 2}])

# The name of the Devoted Sculptor lay over its icons: Ritual 9 and Strength 9 were missing on turn 3 (2026-12-29)
w, seen = TurnWatch(), []
for turn, st in ((2, {"Ritual": 9}), (3, {"Vulnerable": 4}), (4, {"Ritual": 9, "Strength": 18}), (4, {})):
    c = Combat(85, 85, 0, 3, 3, turn, [], [Enemy(100, 162, 0.7, 0.7, statuses=dict(st))])
    w.rituals(c)
    seen.append((c.enemies[0].statuses.get("Ritual"), c.enemies[0].statuses.get("Strength")))
check("Ritual and its Strength are carried on", seen, [(9, None), (9, 9), (9, 18), (9, 18)])
f = la.Foe(None, 100, 162)
g = la.Fight({}, [f], random.Random(1), 85, 85, [])
g._effects(f, [{"type": "apply_power", "power": "Ritual", "amount": 9, "target": "self"}])
first = f.strength
g.end_turn()
check("in the look ahead Ritual gives its Strength every turn, not once", (first, g.foes[0].strength, g.foes[0].grow), (0, 9, 9))

# A card stuck to the pointer took the click on End Turn: the hand without it looked like a new turn (floor 31, 2026-12-29)
def ends(*looks):
    w, turns = TurnWatch(), []
    for read, energy, hand in looks:
        c = Combat(10, 87, 10, energy, 4, read, [Card(n, 0, 0.4, 0.82) for n in hand], [Enemy(12, 22, 0.7, 0.7)])
        w.see(c)
        w.end_turn(c)
        turns.append(c.turn)
    return turns


check("the turn has not ended while nothing has changed", ends((4, 0, ["Anger", "Strike"]), (4, 0, ["Strike"]), (4, 0, ["Anger", "Strike"]),
      (5, 4, ["Defend"])), [4, 4, 4, 5])
check("with fresh energy it has, whatever number was read", ends((4, 0, ["Anger"]), (4, 4, ["Strike"])), [4, 5])

print(f"{passed} passed, {failed} failed")
raise SystemExit(1 if failed else 0)
