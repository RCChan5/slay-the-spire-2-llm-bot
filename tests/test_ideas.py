"""Attack patterns, looking ahead, the boss, the choice of the upgrade and the record of runs, with made-up monsters and
a stand-in model (run: python -m tests.test_ideas)."""

import json
import random
import tempfile
import types
from pathlib import Path

from stsbot import brain, context as cx, giant, ideas, llm, lookahead as la, review, runlog
from stsbot.cards import effects_for
from stsbot.draft import Deck
from stsbot.foresee import Foresight, Seen
from stsbot.notes import Notes
from stsbot.planner import Action, Plan, plan_turn
from stsbot.run import Run
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0
ideas.off = set()


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def move(i, damage=None, hits=1):
    return {"id": i, "name": i.title(), "damage": damage, "hits": hits,
            "intents": ["SingleAttackIntent" if damage else "BuffIntent"]}


def machine(order):
    """Moves that follow each other in a circle."""
    return {"initial": order[0], "states": {a: {"type": "move", "next": b} for a, b in zip(order, order[1:] + order[:1])}}


OGRE = {"name": "Test Ogre", "type": "boss", "acts": ["Act 1 - Test"], "hp": {"min": 60, "max": 60},
        "moves": [move("roar"), move("smash", 20), move("jabs", 5, 2)], "state_machine": machine(["roar", "smash", "jabs"])}
MONSTERS = {"Test Ogre": OGRE}

# ---------- the order of moves
fs = Foresight(MONSTERS.get)


def look(turn, damage=0, hits=1, hp=70, sure_no=False):
    return {i: (d.damage, d.hits, d.source) for i, d in
            fs.look(turn, [Seen("Test Ogre", 60, 60, damage, hits, sure_no=sure_no)], hp, 0).items()}


check("turn 1: the pattern says it does not attack", look(1), {})
check("what comes next is known", fs.coming(0), "Smash (attack for 20)")
check("turn 2: an attack should come and none was read", look(2), {0: (20, 1, "pattern")})
check("a number that is read wins", look(2, 20), {})
check("a number lost again within the turn is kept", look(2), {0: (20, 1, "turn")})
check("turn 3: read as expected", look(3, 5, 2, hp=50), {})
check("back at the start of the circle", look(4, hp=40), {})
check("the tooltip says no attack: no doubt", look(5, sure_no=True, hp=40), {})
check("unknown enemies are left alone", Foresight(MONSTERS.get).look(1, [Seen("Nobody", 30, 30)], 70, 0), {})

# Byrdonis: 17, 19 (Strength 2) and 21 (Strength 4) were read as 7, 9 and 1 in nearly every fight
BYRDONIS = {"name": "Byrdonis", "moves": [move("swoop", 17), move("peck", 3, 3)], "state_machine": machine(["swoop", "peck"])}
SCROLL = {"name": "Scroll", "moves": [move("chomp", 14), move("teeth"), move("chew", 5, 2)],
          "state_machine": machine(["chomp", "teeth", "chew"]), "pattern": ["Chomp -> More Teeth. Each scroll starts at a different move."]}
birds = Foresight({"Byrdonis": BYRDONIS, "Scroll": SCROLL}.get)


def bird(turn, damage, hits=1, strength=0):
    return [(d.damage, d.hits, d.source) for d in birds.look(turn, [Seen("Byrdonis", 81, 81, damage, hits, strength)], 60, 0).values()]


check("a lost first digit is put back by the order of moves",
      [bird(1, 7), bird(1, 7), bird(2, 3, 3), bird(3, 9, strength=2), bird(4, 5, 3, 2), bird(5, 1, strength=4)],
      [[(17, 1, "digit")]] * 2 + [[], [(19, 1, "digit")], [], [(21, 1, "digit")]])
check("a right number stays, plain or weakened, and a weakened one gets its digit back", [bird(1, 17), bird(1, 12), bird(1, 2)],
      [[], [], [(12, 1, "digit")]])
check("enemies that each start with another move: no attack is made up on turn 1",
      birds.look(1, [Seen("Scroll", 32, 32)], 73, 0), {})
check("and what one is read to do sets its order", (birds.look(1, [Seen("Scroll", 32, 32, 14)], 73, 0),
                                                   birds.look(2, [Seen("Scroll", 32, 32)], 59, 0)), ({}, {}))
from stsbot.bot import lost_digit  # noqa: E402
check("a tooltip cut off at its left edge", [lost_digit(*p) for p in ((7, 17), (9, 19), (17, 17), (12, 17), (17, 7), (0, 10))],
      [True, True, False, False, False, False])

# Aeonglass, run 21: Whispering Earring played turn 1, and turn 4's attack was not read
for what, first in (("turn 1 never looked at", 2), ("nor turn 2", 3)):
    fs = Foresight(MONSTERS.get)
    seen = {2: (20, 1, 70), 3: (5, 2, 50), 4: (0, 1, 40)}
    for turn in range(first, 5):
        look(turn, *seen[turn])
    check(f"{what}: the order is known all the same", look(5, hp=40), {0: (20, 1, "pattern")})
fs = Foresight(MONSTERS.get)
check("the first look on turn 2 knows what should come", look(2), {0: (20, 1, "pattern")})

BOTH = dict(OGRE, name="Both", moves=[move("roar"), dict(move("smash", 20), intents=["SingleAttack", "Defend"], effects=[
    {"type": "gain_block", "amount": 33, "target": "self"}]), move("jabs", 5, 2)])
fs = Foresight({"Both": BOTH}.get)
got = []
for turn, damage in ((1, 0), (2, 20), (3, 5)):
    got.append(fs.walled(turn, "Both", 60, 0.7))
    fs.look(turn, [Seen("Both", 60, 60, damage, 2 if turn == 3 else 1, x=0.7)], 70, 0)
    got.append((fs.walled(turn, "Both", 60, 0.7), fs.two_things(0)))
check("the block of its last move is known, and which move is two things", got, [0, (0, False), 0, (0, True), 33, (33, False)])

# Soul Fysh, run 5 of 2026-12-22: the icon of its Intangible was not read, but its last move says what it is.
FYSH = {"name": "Fysh", "moves": [move("gaze", 7), dict(move("fade"), effects=[
    {"type": "apply_power", "power": "Intangible", "amount": 2, "target": "self"}]), move("scream", 10)],
        "state_machine": machine(["gaze", "fade", "scream"])}
fs2 = Foresight({"Fysh": FYSH}.get)
gained = []
for turn, damage in ((1, 7), (2, 0), (3, 10), (4, 7)):
    before = fs2.gained(turn, "Fysh", 211, 0.7)
    fs2.look(turn, [Seen("Fysh", 211, 100, damage, x=0.7)], 60, 0)
    gained.append((before, fs2.gained(turn, "Fysh", 211, 0.7)))
check("what its last move gave it, before and after the turn's first look", gained,
      [([], []), ([], []), ([("Intangible", 2)], [("Intangible", 2)]), ([], [])])
check("nothing for an enemy that was not followed", fs2.gained(4, "Fysh", 90, 0.7), [])

# ---------- looking ahead
real_monster, cx.monster = cx.monster, MONSTERS.get
CARDS = {"Strike": (1, "Deal 6 damage.", "Attack"), "Defend": (1, "Gain 5 Block.", "Skill"),
         "Bash": (2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")}


def combat(hand, foe_hp, damage, hp=40):
    cards = [Card(n, CARDS[n][0], 0.4, 0.82, effects_for(n, *CARDS[n][1:])) for n in hand]
    return Combat(hp, 80, 0, 3, 3, 2, cards, [Enemy(foe_hp, 60, 0.65, 0.7, damage, 1)])


deck = Deck.starter().cards
c = combat(["Strike", "Strike", "Defend", "Defend", "Bash"], 60, 20)
options = []
plan_turn(c, options)
plans = la.ranked(c, options, deck, [{"smash"}], ["Test Ogre"], 1)
check("the first plan knows its lead over the next best", (plans[0].behind, plans[0].tries > 0, plans[0].lead), (0.0, True, min(p.behind for p in plans[1:] if p.behind is not None)))
check("different turns are compared", len(plans) >= 2 and plans[0].ahead.startswith("costs least"), True)
check("the same question gives the same answer",
      [p.actions for p in la.ranked(c, options, deck, [{"smash"}], ["Test Ogre"], 1)], [p.actions for p in plans])
f = la.from_screen(c, deck, [{"smash"}], ["Test Ogre"], random.Random(1))
f.end_turn()
check("an unblocked turn costs the attack read on screen", f.hp, 20)
check("then the next move of its order comes", f.attack(f.foes[0]), (5, 2))
kill = combat(["Strike", "Strike", "Defend"], 12, 20)
options = []
plan_turn(kill, options)
best = la.ranked(kill, options, deck, [{"smash"}], ["Test Ogre"], 1)[0]
check("a kill stays the best turn", sorted(kill.hand[a.card].name for a in best.actions)[-2:], ["Strike", "Strike"])
# a boss with so much HP left that its share once outweighed a death: 37 HP, and 39 are coming
big = combat(["Strike", "Strike", "Strike", "Defend", "Defend"], 400, 39, hp=37)
big.enemies[0].max_hp = 400
options = []
plan_turn(big, options)
plans2 = la.ranked(big, options, deck, [{"smash"}], ["Test Ogre"], 1)
check("living goes before dying, also against 400 HP", sum(big.hand[a.card].name == "Defend" for a in plans2[0].actions), 2)
start = la.from_screen(big, deck, [{"smash"}], ["Test Ogre"], random.Random(1))
block, attack = (Plan([Action(i, t) for i, t in x]) for x in ([(3, None), (4, None)], [(0, 0), (1, 0), (2, 0)]))
check("dying now costs more than blocking now", la.play_on(start, attack, random.Random(1))[0]
      > la.play_on(start, block, random.Random(1))[0], True)
giant_c = combat(["Strike", "Strike", "Strike", "Defend", "Defend"], 9999, 39, hp=37)
giant_c.enemies[0].statuses = {giant.ERUPTING: 1}
options = []
now = plan_turn(giant_c, options)
check("an erupting Giant is left to the planner", la.ranked(giant_c, options, deck, [set()], [giant.NAME], 1) is options, True)
check("which blocks", sum(giant_c.hand[a.card].name == "Defend" for a in now.actions), 2)
# the Giant falls: nothing happens that turn, and it explodes at the end of the next one
BOSS = {"name": giant.NAME, "moves": [move("ram", 10)], "state_machine": machine(["ram"])}


def fallen(hp, hand):
    rules = {n: la.CardRule(effects_for(n, *CARDS[n][1:]), CARDS[n][0]) for n in CARDS}
    foe = la.Foe(BOSS, 6, 240, "ram")
    foe.steam = 30
    f = la.Fight(rules, [foe], random.Random(1), hp, 80, ["Defend"] * 5)
    f.hand, f.energy, f.turn = list(hand), 3, 5
    return f


f = fallen(40, ["Strike"])
f.play(0, 0)
check("at 0 HP the fight is not over", (f.over, f.view().enemies[0].incoming), (False, 0))
f.end_turn()
check("it did nothing, and explodes this turn", (f.hp, f.view().enemies[0].incoming), (40, 30))
for _ in range(3):
    f.play(0, None)
f.end_turn()
check("block stops a part of it, then the fight is won", (f.hp, f.over), (25, True))
f = fallen(10, ["Strike"])
f.play(0, 0)
f.end_turn()
f.end_turn()
check("without the HP for it, the kill was a death", f.hp <= 0, True)

# Stomp and Intangible, played on
stomp = la.CardRule(effects_for("Stomp", "Deal 12 damage to ALL enemies. Costs 1 less for each Attack played this turn.", "Attack"), 3)
f = la.Fight({"Strike": la.CardRule(effects_for("Strike", *CARDS["Strike"][1:]), 1), "Stomp": stomp}, [la.Foe(OGRE, 60, 60, "roar")], random.Random(1), 40, 80, [], 3)
f.hand, f.energy = ["Strike", "Stomp"], 3
f.play(0, 0)
check("Stomp costs 2 after an Attack", f.view().hand[0].cost, 2)
f.play(0, None)
check("and is paid so", (f.energy, f.foes[0].hp), (0, 42))
f.foes[0].ghost, f.hand, f.energy = 1, ["Strike"], 3
f.play(0, 0)
check("a hit on Intangible deals 1", f.foes[0].hp, 41)
f.end_turn()
check("Intangible wears off", f.foes[0].ghost, 0)
f._effects(f.foes[0], [{"type": "apply_power", "power": "Intangible", "amount": 1, "target": "self"}])
check("and covers the turn after it is gained", f.foes[0].ghost, 1)

# Powers that act later
text = "The first time you gain Block from a card each turn, double the amount gained."
rules = {"Defend": la.CardRule(effects_for("Defend", *CARDS["Defend"][1:]), 1),
         "Unmovable": la.CardRule(effects_for("Unmovable", text, "Power"), 2, powers=la.powers_of(text))}
f = la.Fight(rules, [la.Foe(OGRE, 60, 60, "roar")], random.Random(1), 40, 80, [], 4)
f.hand, f.energy = ["Unmovable", "Defend", "Defend"], 4
f.play(0, None)
f.play(0, None)
f.play(0, None)
check("Unmovable doubles the first block of a turn", f.block, 15)
check("a Power's later effects do not count as done when it is played",
      [(e.block, e.energy, e.strength) for e in (effects_for("X", t, "Power") for t in (
          "At the start of your turn, lose 1 HP and gain 8 Block.", "Gain 1 Energy at the start of each turn.",
          "At the start of your turn, gain 2 Strength.", "Gain 2 Strength."))], [(0, 0, 0)] * 3 + [(0, 0, 2)])
check("the prompt says how the turns go on", "played each one on" in brain.fight_prompt(c, plans, ["Test Ogre"], []), True)

# ---------- the boss
notes = Notes()
notes.boss = [1, "Test Ogre"]
check("the boss is in the notes", "This act's boss: Test Ogre, 60 HP; attacks: Smash 20, Jabs 5 x2" in "\n".join(notes.run_lines()), True)
check("it is saved with them", Notes(json.loads(json.dumps(notes.as_dict() if hasattr(notes, "as_dict") else
                                                          {"boss": notes.boss}))).boss, [1, "Test Ogre"])
ideas.off = {"boss"}
check("switched off: not there", "Test Ogre" in "\n".join(notes.run_lines()), False)
ideas.off = set()
cx.monster = real_monster

# ---------- rules by decision
stored = ["Take Barricade when offered", "Keep energy for block on big attack turns", "Something else entirely"]
real_stored, review.stored_rules = review.stored_rules, lambda build=None: list(stored) if build is None else []
check("a fight gets the fight's rules and those that fit nothing", review.learned_rules(None, "fight"), stored[1:])
check("a card pick gets the draft's", review.learned_rules(None, "cards"), [stored[0], stored[2]])
check("without a kind: all", review.learned_rules(), stored)
review.stored_rules = real_stored

# ---------- run 7 of 2026-12-22: Thorns, Vital Spark, and what monsters put on the player
CARDS["Twin Strike"] = (1, "Deal 5 damage twice.", "Attack")


def fight7(hand, foe_hp=60, damage=0, hits=1, block=0, mine=None, played=0, **its):
    c = combat(hand, foe_hp, damage, 55)
    c.block, c.statuses, c.played = block, mine or {}, played
    c.enemies[0].intent_hits, c.enemies[0].statuses = hits, {k.replace("_", " "): n for k, n in its.items()}
    return c


def plays(c):
    return sorted(c.hand[a.card].name for a in plan_turn(c).actions)


check("no attack into Thorns that cost more than they bring", plays(fight7(["Twin Strike", "Strike"], Thorns=5)), [])
check("a kill is paid for with every hit", (plays(fight7(["Twin Strike"], 10, 20, Thorns=5)),
      "pay 10 HP" in plan_turn(fight7(["Twin Strike"], 10, 20, Thorns=5)).why), (["Twin Strike"], True))
check("block takes the Thorns", "pay" in plan_turn(fight7(["Strike"], 60, block=8, Thorns=5)).why, False)
low = fight7(["Strike"], 6, 20, Thorns=5)
low.hp = 5
check("never to death", plays(low), [])
check("Vital Spark: a Defend against three hits costs more than it blocks",
      [plays(fight7(["Defend"], 60, 5, 3, Vital_Spark=n)) for n in (0, 2)], [["Defend"], []])
check("against one hit it is still worth it", plays(fight7(["Defend"], 60, 15, Vital_Spark=2)), ["Defend"])
check("Sloth: three cards a turn", [len(plays(fight7(["Strike"] * 3, mine={"Sloth": 3}, played=n))) for n in (0, 1, 3)], [3, 2, 0])
check("and Qwen4 cannot pick a fourth", brain._match_card("Strike", fight7(["Strike"], mine={"Sloth": 3}, played=3), 3), None)
told = brain.fight_prompt(fight7(["Strike"], 60, 5, 3, mine={"Sloth": 3}, played=1, Thorns=5, Vital_Spark=2), [], ["Test Ogre"], [])
check("it is told", [w in told for w in ("only 2 more card(s)", "THORNS 5", "VITAL SPARK 2")], [True] * 3)


def goes_on(c, *cards, end=False):
    f = la.from_screen(c, deck + [types.SimpleNamespace(name="Twin Strike", kind="Attack", text="Deal 5 damage twice.")],
                       [{"smash"}], ["Test Ogre"], random.Random(1))
    for n in cards:
        f.play(f.hand.index(n), 0)
    if end:
        f.end_turn()
    return f


check("Thorns in the turns ahead", goes_on(fight7(["Twin Strike"], Thorns=5), "Twin Strike").hp, 45)
f = goes_on(fight7(["Defend"], 60, 5, 3, Vital_Spark=2), "Defend")
check("Vital Spark there", (f.attack(f.foes[0]), f.view().enemies[0].incoming), ((7, 3), 21))
f.end_turn()
check("it is gone the next turn", (f.hp, f.taint), (55 - 16, 0))
f = goes_on(fight7([], mine={"Mind Rot": 1, "Disintegration": 6, "Sloth": 3}), end=True)
check("a card fewer, 6 damage, and three cards", (len(f.hand), f.hp, f.view().plays_left), (4, 49, 3))

# ---------- run 9: the Lagavulin Matriarch was woken on turn 1
cx.monster = MONSTERS.get
CARDS["Inflame"] = (1, "Gain 2 Strength.", "Power")
check("a sleeping enemy is left alone, Powers are played", plays(fight7(["Strike", "Strike", "Inflame"], Asleep=3)), ["Inflame"])
check("on its last sleeping turn it is attacked", plays(fight7(["Strike", "Strike", "Inflame"], Asleep=1)), ["Inflame", "Strike", "Strike"])
check("a kill wakes nobody", plays(fight7(["Strike"], 6, Asleep=3)), ["Strike"])
told = brain.fight_prompt(fight7(["Strike"], Asleep=3), [], ["Test Ogre"], [])
check("Qwen4 is told to wait", ("ASLEEP 3" in told, "spend the turn on damage" in told), (True, False))
f = goes_on(fight7(["Strike"], Asleep=2, Plating=5), end=True)
check("asleep it does nothing, and its Plating gives block", (f.hp, f.foes[0].asleep, f.foes[0].block, f.attack(f.foes[0])), (55, 1, 4, (0, 1)))
f.end_turn()
check("then it wakes by itself", (f.hp, f.foes[0].asleep, f.attack(f.foes[0])[0] > 0), (55, 0, True))
f = goes_on(fight7(["Strike"], Asleep=3), "Strike", end=True)
check("a hit wakes it: quiet this turn, awake the next", (f.hp, f.foes[0].asleep, f.attack(f.foes[0])[0] > 0), (55, 0, True))
f = goes_on(fight7(["Twin Strike", "Strike"], Personal_Hive=1), "Twin Strike")
check("Personal Hive: a Dazed in the draw pile for each hit", (f.draw.count("Dazed"), f.view().enemies[0].statuses["Personal Hive"]), (2, 1))
f.draw = ["Dazed"] * 9
f.end_turn()
check("a drawn Dazed cannot be played and is gone after the turn", (f.hand, plan_turn(f.view()).actions), (["Dazed"] * 5, []))
f.end_turn()
check("it does not come back", "Dazed" in f.discard, False)
cx.monster = real_monster
from stsbot.turnwatch import TurnWatch  # noqa: E402

w = TurnWatch()


def sleeps(turn, foe_hp=60, damage=0, **its):
    c = fight7(["Strike"], foe_hp, damage, **its)
    c.turn = turn
    w.sleepers(c)
    return c.enemies[0].statuses


check("Asleep and Plating go on when their icons are not read", [sleeps(1, Asleep=3, Plating=12), sleeps(2), sleeps(3), sleeps(4)],
      [{"Asleep": 3, "Plating": 12}, {"Asleep": 2, "Plating": 12}, {"Asleep": 1, "Plating": 11}, {}])
sleeps(1, Asleep=3)
check("not after it lost HP, or when it attacks", (sleeps(2, 50), sleeps(1, Asleep=3), sleeps(2, damage=19)), ({}, {"Asleep": 3}, {}))
c = fight7(["Strike"], 40, 5)
c.enemies.append(Enemy(42, 42, 0.85, 0.7, 5, 1))
parts = ["Decimillipede", "Decimillipede"]
from types import SimpleNamespace as _S
advised = lambda who, kills: "Prefer the kill" in brain.fight_prompt(c, [_S(actions=[], why=f"kill {kills}, take 5 of 5", ahead="")], who, [])
check("a kill is praised, but not of one part while another lives",
      [advised(["Louse", "Louse"], 1), advised(parts, 1), advised(parts, 2)], [True, False, True])
check("a part that comes back", (brain.fight_prompt(c, [], parts, []).count("REATTACH"), c.enemies.pop() and
      brain.fight_prompt(c, [], parts[:1], []).count("REATTACH")), (2, 0))
PART = {"id": "decimillipede_segment", "name": "Decimillipede", "starting_powers": [{"power": "Reattach", "amount": 25}],
        "moves": [move("WRITHE_MOVE", 5, 2), move("CONSTRICT_MOVE", 8), move("BULK_MOVE", 6)]}
parts_seen = TurnWatch()


def left_of(turn, *alive):
    c = fight7(["Strike"], alive[0], 5)
    c.enemies = [Enemy(n, 44, 0.5 + i / 10, 0.7, 6, 1) for i, n in enumerate(alive)]
    c.turn = turn
    parts_seen.reattach(c, [PART] * len(alive))
    return c


check("killed on turn 1, back on turn 3", [left_of(1, 44, 44, 44).down, left_of(1, 44, 44).down, left_of(2, 44, 44).down,
                                          left_of(3, 44, 44, 25).down], [[], [2], [1], []])
check("killed with the last card of turn 3, another on turn 4", [left_of(4, 44, 25).down, left_of(4, 25).down], [[1], [1, 2]])
check("a part that one look missed", [left_of(6, 44, 25, 25).down, left_of(6, 44, 25).down, left_of(6, 44, 25, 25).down],
      [[], [2], []])
c = left_of(6, 20)
check("Qwen4 is told that the last one wins the fight", "WINS the fight" in brain.fight_prompt(c, [], parts[:1], []), True)
real_monster, cx.monster = cx.monster, lambda name: PART
f = la.from_screen(c, [], [{"BULK_MOVE"}], ["Decimillipede"], random.Random(1))
check("dead parts are played on", [(x.hp, x.gone) for x in f.foes], [(20, 0), (0, 2), (0, 2)])
f.end_turn()
check("not back yet", [x.hp for x in f.foes], [20, 0, 0])
f.end_turn()
check("back with 25 HP, and they attack", ([x.hp for x in f.foes], all(f.attack(x)[0] for x in f.foes)), ([20, 25, 25], True))
f.hurt(f.foes[0], 99)
f.hurt(f.foes[1], 99)
check("not won while one lives", f.over, False)
f.hurt(f.foes[2], 99)
check("won once all are dead", f.over, True)
cx.monster = real_monster
fs4 = Foresight({"Decimillipede": PART}.get)


def part_look(turn, damage, hits=1):
    fs4.look(turn, [Seen("Decimillipede", 44, 44, damage, hits)] if damage else [], 70, 0)
    return fs4.states(0) if damage else None


check("its order of moves, new after it was dead", [part_look(1, 5, 2), part_look(2, 8), part_look(3, 0), part_look(4, 0),
                                                 part_look(5, 5, 2)],
      [{"WRITHE_MOVE"}, {"CONSTRICT_MOVE"}, None, None, {"WRITHE_MOVE"}])
c = fight7(["Strike"], 60, 19)
c.turn = 3
w.sleepers(c)
check("Qwen4 is told that it is awake", "AWAKE" in brain.fight_prompt(c, [], ["Matriarch"], []), True)

DEMON = {"name": "Demon", "moves": [move("ponder", 11), move("curse"), move("slap", 17)],
         "state_machine": {"initial": "ponder", "states": {
             "ponder": {"type": "move", "next": "which"}, "which": {"type": "conditional", "branches": [{"to": "curse"}, {"to": "slap"}]},
             "curse": {"type": "move", "next": "slap"}, "slap": {"type": "move", "next": "ponder"}}}}


def reads(*damages):
    fs = Foresight({"Demon": DEMON}.get)
    fs.look(1, [Seen("Demon", 379, 379, 11)], 60, 0)
    return [len(fs.look(2, [Seen("Demon", 379, 300, d)], 50, 0)) for d in damages][-1]


check("15 after an impossible 82, then nothing: no attack; a plain 17 is kept", [reads(82, 15, 0), reads(17, 0)], [0, 1])

# ---------- which card to upgrade
answers = []
real_ask, llm.ask = llm.ask, lambda *a, **k: answers.pop(0)
answers += [{"card": "bash", "reason": "r"}, {"card": "Nonsense"}, None]
ask = lambda: brain.decide_upgrade(["Bash", "Strike"], Deck.starter(), 6, "flexible", None, 70, 80, ["elite"])[0]
check("Qwen4's card, or none for the rules to decide", [ask() for _ in range(3)], ["Bash", None, None])
llm.ask = real_ask

# ---------- the record of runs
runlog.RUNS_FILE = Path(tempfile.mkdtemp()) / "runs.jsonl"
run = Run()
run.floor, run.version = 17, "older"
rec = runlog.add(run, False)
check("a run is recorded", (runlog.load(), rec["floor"], rec["mixed"]), ([rec], 17, True))
check("and shown by version", f"{runlog.VERSION}: 1 run(s), 0 won, floor 17.0" in runlog.table(runlog.load()), True)

# ---------- the bot's check of what it read
try:
    from stsbot.bot import Bot, boss_name
except (ImportError, AttributeError, OSError) as e:  # the screen and mouse of another system
    print(f"(the bot itself is not tested here: {e})")
else:
    from stsbot import bot as botmod
    fake = types.SimpleNamespace(monster=MONSTERS.get, available=lambda: True, bosses=lambda act=None: ["Test Ogre"])
    real_cx, botmod.cx = botmod.cx, fake
    b = Bot.__new__(Bot)
    b.play, b.foresight, b.intent_places, b.doubts_checked = True, Foresight(MONSTERS.get), {}, set()
    b.say, b.log = lambda m: None, lambda **k: None
    looked = []
    b.look_again = lambda img, c, i, two: looked.append(i)
    for turn in (1, 2, 2):
        c = Combat(70, 80, 0, 3, 3, turn, [], [Enemy(60, 60, 0.65, 0.7, 0, 1)])
        b.check_patterns(None, c, ["Test Ogre"])
    check("an attack that could not be read counts, after one more look", (c.enemies[0].incoming, looked), (20, [0]))
    check("and the prompt says so", "NO NUMBER COULD BE READ" in brain.fight_prompt(c, [], ["Test Ogre"], []), True)
    check("the boss's name from a tooltip", [boss_name(t, 1) for t in ("TEST OGRE awaits", "Test 0gre", "Map")],
          ["Test Ogre", "Test Ogre", ""])
    botmod.cx = real_cx

# ---------- numbers and quiet enemies that need no second look (switch "intents")
fs = Foresight(MONSTERS.get)
kept = []
for turn, damage, hits in ((1, 0, 1), (2, 20, 1), (3, 5, 2)):
    f = fs.peek(turn, [Seen("Test Ogre", 60, 60, damage, hits)], 70, 0)
    kept.append((f.quiet(0), f.shows(0, 20, 1), f.shows(0, 5, 2), f.shows(0, 26, 1), f.shows(0, 30, 1)))
    before = fs.turn
    look(turn, damage, hits, hp=70 if turn < 3 else 50)
    kept.append(before)
check("turn 1 quiet, turn 2 smash (30 when Vulnerable, never a misread 26), turn 3 jabs; peeking changes nothing", kept,
      [(True, False, False, False, False), 0, (False, True, False, False, True), 1, (False, False, True, False, False), 2])
check("an enemy without a known order is never trusted", (Foresight(MONSTERS.get).peek(4, [Seen("Test Ogre", 60, 60, 20)], 70, 0).shows(0, 20, 1),
                                                         Foresight(MONSTERS.get).peek(1, [Seen("Nobody", 60, 60)], 70, 0).quiet(0)), (False, False))


def first_look(number, on, played=0, turn=2, tooltip="intends to Attack for 20 damage"):
    """The first look at a turn on which the Ogre should smash (turn 1: roar): tooltips asked for, waits, what is counted, the log."""
    from stsbot import bot as botmod
    b = botmod.Bot.__new__(botmod.Bot)
    asked, waits, logged = [], [], []
    b.play, b.intent_cache, b.intent_seen, b.clear_intents, b.intent_read, b.intent_retry = True, {}, {}, {}, None, 0
    b.name_cache, b.watch = {(0.7, 60): "Test Ogre"}, types.SimpleNamespace(cards=played)
    b.foresight = Foresight(MONSTERS.get)
    if turn == 2:
        b.foresight.look(1, [Seen("Test Ogre", 60, 60, x=0.7)], 70, 0)
    b.say, b.log = lambda m: None, lambda **k: logged.append({k2: v for k2, v in k.items() if k2 in ("what", "used", "tooltip", "found")})
    b.tooltip = lambda *a: asked.append(1) or tooltip
    b.move, b.frame, b.crop_read = lambda *a: None, lambda: None, lambda *a: []
    saved = botmod.red_icon, botmod.pause, botmod.cx, ideas.off
    botmod.red_icon, botmod.pause = lambda *a: True, lambda s: waits.append(s)
    botmod.cx = types.SimpleNamespace(available=lambda: True, monster=MONSTERS.get)
    ideas.off = set() if on else {"intents"}
    foe = Enemy(60, 60, 0.7, 0.7, number, 1, intent_pos=(0.7, 0.4) if number else None)
    c = Combat(70, 80, 0, 3, 3, turn, [], [foe])
    try:
        b.intent_details(None, c)
        b.reread_intents(c)
    finally:
        botmod.red_icon, botmod.pause, botmod.cx, ideas.off = saved
    return len(asked), len(waits), foe.incoming, logged


check("the expected attack needs no tooltip", first_look(20, True), (0, 0, 20, [{"what": "attack", "used": True}]))
check("switched off: the tooltip is read, and the log compares", first_look(20, False),
      (1, 0, 20, [{"what": "attack", "used": False, "tooltip": (True, 20, 1)}]))
check("a tooltip that lost a digit does not replace the number", first_look(26, True, tooltip="6 damage. Aggressive This enemy intends to Attack for 6 damage"),
      (1, 0, 26, [{}]))
check("another number is hovered", first_look(26, True), (1, 0, 20, []))
check("so is every number after a card was played", first_look(20, True, played=1), (1, 0, 20, []))
check("no attack expected, none read: no second look", first_look(0, True, turn=1), (0, 0, 0, [{"what": "quiet", "used": True}]))
check("switched off: looked at again, and logged", first_look(0, False, turn=1), (0, 1, 0, [{"what": "quiet", "used": False, "found": []}]))
check("an attack expected and none read: looked at again", first_look(0, True), (0, 1, 0, []))

from tools import intentreport  # noqa: E402
check("the report's verdicts", [intentreport.verdict(r) for r in (
    {"what": "attack", "number": [20, 1], "tooltip": [True, 20, 1]}, {"what": "attack", "number": [20, 1], "tooltip": [True, 26, 1]},
    {"what": "attack", "number": [20, 1], "tooltip": [None, 0, 1]}, {"what": "quiet", "found": []}, {"what": "quiet", "found": [12]})],
    ["right", "wrong", "unread", "right", "wrong"])

# ---------- the unchanging part of Qwen4's question first (switch "order")
asked, was = {}, ideas.off
c = Combat(50, 80, 0, 3, 3, 2, [Card("Strike", 1, 0.5, 0.9)], [Enemy(60, 60, 0.7, 0.7, 20, 1)])
for name in ("now", "order"):
    ideas.off = {"order"} if name == "now" else set()
    asked[name] = brain.fight_prompt(c, [], ["Test Ogre"], ["Anchor"], build_plan="Strength first.", notes=["This run: 2 fights."])
ideas.off = was
check("the order changes, not the words", sorted(l for l in asked["now"].splitlines() if l), sorted(l for l in asked["order"].splitlines() if l))
check("the relics come first, then HP; as now HP is first", [asked[k].splitlines()[0][:7] for k in ("now", "order")], ["Turn 2.", "Relics:"])
at = asked["order"].index("Turn 2.")
c.hp, c.turn = 31, 3
ideas.off = set()
check("all before HP is the same a turn later", brain.fight_prompt(c, [], ["Test Ogre"], ["Anchor"], build_plan="Strength first.")[:at], asked["order"][:at])
ideas.off = was

print(f"test_ideas: {passed} passed, {failed} failed")
raise SystemExit(1 if failed else 0)
