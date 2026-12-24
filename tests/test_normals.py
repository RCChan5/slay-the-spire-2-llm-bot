"""Powers of normal enemies (run: python -m tests.test_normals). Made-up monsters, no game needed."""

import random
import sys

from stsbot import brain, lookahead as la
from stsbot.cards import effects_for
from stsbot.draft import DeckCard
from stsbot.planner import plan_turn
from stsbot.relicrules import rules
from stsbot.screen import Card, Combat, Enemy
from stsbot.turnwatch import TurnWatch

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


TEXT = {"Strike": (1, "Deal 6 damage.", "Attack"), "Defend": (1, "Gain 5 Block.", "Skill"), "Inflame": (1, "Gain 2 Strength.", "Power"),
        "Twin Strike": (1, "Deal 5 damage twice.", "Attack"), "Wall": (1, "Gain 20 Block.", "Skill")}


def card(name):
    cost, text, kind = TEXT[name]
    return Card(name, cost, 0.0, 0.0, effects_for(name, text, kind))


def foe(hp, damage=0, hits=1, block=0, **statuses):
    return Enemy(hp, max(hp, 60), 0.7, 0.7, damage, hits, block=block, statuses={k.replace("_", " "): v for k, v in statuses.items()})


def best(hand, *foes, energy=1, **statuses):
    c = Combat(50, 80, 0, energy, 3, 3, [card(n) for n in hand], list(foes), statuses=statuses)
    p = plan_turn(c)
    return [(c.hand[a.card].name, a.target) for a in p.actions], p.why


def monster(id="x", powers=(), moves=(), **more):
    return {"id": id, "name": id, "hp": {"min": 60, "max": 60}, "starting_powers": [{"power": p, "amount": n} for p, n in powers],
            "moves": [{"id": i, "damage": d, "hits": None, "intents": ["SingleAttack"] if d else ["Buff"],
                       "effects": [{"type": "apply_power", "power": p, "amount": n, "target": t} for p, n, t in effects]}
                      for i, d, effects in moves],
            "state_machine": {"initial": moves[0][0] if moves else None,
                              "states": {m[0]: {"type": "move", "next": moves[(k + 1) % len(moves)][0]} for k, m in enumerate(moves)}}, **more}


def world(*foes, hand=("Strike",) * 5):
    rules = {n: la.CardRule(effects_for(n, t, k), c) for n, (c, t, k) in TEXT.items()}
    f = la.Fight(rules, list(foes), random.Random(1), 50, 80, ["Strike"] * 10)
    f.hand, f.turn, f.energy = list(hand), 1, 9
    return f


def one(m, hp=60, state=None):
    return la.Foe(m, hp, hp, state or (m["moves"][0]["id"] if m["moves"] else None))


# ---------- this turn
check("Flutter: half damage", "deal 3" in best(["Strike"], foe(40, Flutter=5))[1], True)
check("its last hit stuns it", "take 0 of 0" in best(["Twin Strike"], foe(40, 21, Flutter=2))[1], True)
check("Soar: half damage", "deal 3" in best(["Strike"], foe(40, Soar=1))[1], True)
check("Burrowed: the last block stuns it", best(["Strike", "Defend"], foe(40, 23, block=6, Burrowed=1))[0], [("Strike", 0)])
check("not reached: block instead", best(["Strike", "Defend"], foe(40, 23, block=20, Burrowed=1))[0], [("Defend", None)])
check("Illusion: the leader first", best(["Strike"], foe(6, Illusion=1), foe(40))[0], [("Strike", 1)])
check("unless killing it stops an attack", best(["Strike"], foe(6, 16, Illusion=1), foe(40))[0], [("Strike", 0)])
check("Ravenous: a death stuns the others", "take 0 of 0" in best(["Strike"], foe(6, 8, Ravenous=4), foe(25, 8, Ravenous=4))[1], True)
check("Galvanic: a Power costs HP", "pay 6 HP" in best(["Inflame"], foe(60, Galvanic=6))[1] or best(["Inflame"], foe(60, Galvanic=6))[0] == [], True)
check("after block it does not", best(["Inflame", "Wall"], foe(60, 5, Galvanic=6), energy=2)[0], [("Wall", None), ("Inflame", None)])
check("Constrict: block stops it", "take 0 of 5" in best(["Defend"], foe(60, Constricts=1), Constrict=5)[1], True)
check("it ends with its enemy", "take 0 of 0" in best(["Strike"], foe(6, Constricts=1), foe(60), Constrict=5)[1], True)
check("Surprise: the fight goes on", "deal 6" in best(["Strike", "Strike"], foe(6, Surprise=1), energy=2)[1], True)

# ---------- the turns after it
f = world(one(monster(powers=[("Curl Up", 14)], moves=[("HIT", 5, [])])), hand=["Twin Strike", "Strike"])
f.play(0, 0)
check("Curl Up: after the whole card", (f.foes[0].hp, f.foes[0].block, f.foes[0].curl), (50, 14, 0))
f = world(one(monster(powers=[("Territorial", 1)], moves=[("HIT", 5, [])])))
f.end_turn()
check("Territorial: 1 Strength each turn", f.foes[0].strength, 1)
f = world(one(monster(powers=[("Suck", 3)], moves=[("HIT", 5, [])])))
f.end_turn()
check("Suck: Strength for a hit that got through", f.foes[0].strength, 3)
f = world(one(monster(powers=[("Paper Cuts", 2)], moves=[("HIT", 5, [])])))
f.end_turn()
check("Paper Cuts: Max HP is gone", (f.max_hp, f.cut), (78, 2))
bug = monster(powers=[("Imbalanced", 1)], moves=[("HIT", 5, [])])
bug["moves"].append({"id": la.DIZZY, "damage": None, "hits": None, "intents": ["Stun"], "effects": []})
bug["state_machine"]["states"][la.DIZZY] = {"type": "move", "next": "HIT"}
for block, want in ((5, la.DIZZY), (4, "HIT")):
    f = world(one(bug))
    f.block = block
    f.end_turn()
    check(f"Imbalanced: {block} block against 5", f.foes[0].state, want)
mole = monster(moves=[("DIG", None, [("Burrowed", 1, "self")]), ("HIT", 23, [])])
mole["moves"].append(bug["moves"][-1])
mole["state_machine"]["states"][la.DIZZY] = {"type": "move", "next": "DIG"}
f = world(one(mole))
f.end_turn()
f.foes[0].block = 10
f.end_turn()
check("Burrowed: the block stays", f.foes[0].block, 10)
f.hurt(f.foes[0], 12)
check("without it: stunned", (f.attack(f.foes[0]), f.foes[0].hp), ((0, 1), 58))
f = world(one(monster(powers=[("Illusion", 1)], moves=[("HIT", 5, [])]), 6), one(monster("boss", moves=[("HIT", 5, [])])))
f.play(0, 0)
f.end_turn()
check("Illusion: back with full HP", (f.foes[0].hp, f.hp), (6, 45))
thief = monster(powers=[("Possess Strength", 1)], moves=[("SMOG", None, [("Strength", -2, "player"), ("Strength", 2, "self")]), ("HIT", 5, [])])
f = world(one(thief, 6))
f.end_turn()
low = f.strength
f.hurt(f.foes[0], 9)
check("Possess Strength: it comes back", (low, f.strength), (-2, 0))
f = world(one(monster(powers=[("Stock", 2)], moves=[("HIT", 5, []), (la.BOOT_UP, None, [("Strength", 3, "self")])]), 6))
f.play(0, 0)
last = la.restock(la.restock(la.Foe(f.foes[0].m, 60, 60)))
check("Stock: the last one boots up to twice the Strength", (last.stock, last.strength), (0, 3))
check("Stock: the next one comes", ([x.hp for x in f.foes], f.foes[1].stock, f.over), ([0, 16], 1, False))
f = world(one(monster(powers=[("Escape Artist", 2)], moves=[("HIT", 5, [])])))
f.end_turn()
still = f.over
f.end_turn()
check("Escape Artist: gone with the card", (still, f.over, f.robbed), (False, True, 1))
f = world(one(monster(powers=[("Ravenous", 4)], moves=[("HIT", 5, [])]), 6), one(monster(powers=[("Ravenous", 4)], moves=[("HIT", 5, [])])))
f.play(0, 0)
f.end_turn()
check("Ravenous: stunned once, stronger for good", (f.hp, f.attack(f.foes[1])[0]), (50, 9))
f = world(one(monster("living_shield", [("Rampart", 25)], [("HIT", 6, [])])), one(monster("turret_operator", moves=[("HIT", 3, [])])))
f.end_turn()
check("Rampart: block for the Turret Operator", [x.block for x in f.foes], [0, 25])
snake = monster(moves=[("GRIP", None, [("Constrict", 3, "player")]), ("HIT", 7, [])])
f = world(one(snake))
f.end_turn()
f.end_turn()
check("Constrict on the turns after it", f.hp, 50 - 3 - 7)
f = world(one(monster(powers=[("Galvanic", 6)], moves=[("HIT", 5, [])])), hand=["Inflame"])
f.play(0, None)
check("Galvanic", f.hp, 44)

# ---------- cards whose effect comes later in the turn or the fight
TEXT |= {"Unrelenting": (2, "Deal 14 damage. The next Attack you play costs 0 Energy.", "Attack"),
         "One-Two Punch": (1, "This turn, your next Attack is played an extra time.", "Skill"),
         "The Bomb": (2, "At the end of 3 turns, deal 40 damage to ALL enemies.", "Skill"),
         "Colossus": (1, "Gain 4 Block. You receive 50% less damage from Vulnerable enemies this turn.", "Skill"),
         "Flame Barrier": (2, "Gain 12 Block. Whenever you are attacked this turn, deal 4 damage back.", "Skill")}
HIT = monster(moves=[("HIT", 20, [])])
f = world(one(HIT), hand=["Unrelenting", "Twin Strike", "Strike"])
for _ in range(3):
    f.play(0, 0)
check("the next Attack is free, the one after it is not", f.energy, 9 - 2 - 1)
f = world(one(HIT), hand=["One-Two Punch", "Strike", "Strike"])
f.play(0, None)
f.play(0, 0)
f.play(0, 0)
check("one Attack is played twice", f.foes[0].hp, 60 - 18)
f = world(one(HIT, 100), hand=["The Bomb"])
f.play(0, None)
left = []
for _ in range(3):
    f.hp = 50
    f.end_turn()
    left.append(f.foes[0].hp)
check("The Bomb goes off at the end of the third turn", left, [100, 100, 60])
f = world(one(HIT), hand=["Colossus"])
f.foes[0].vuln = 2
f.play(0, None)
f.end_turn()
check("Colossus: half of 20, 4 blocked", f.hp, 44)
f = world(one(HIT), hand=["Flame Barrier"])
f.play(0, None)
f.end_turn()
check("Flame Barrier: 12 blocked, 4 back", (f.hp, f.foes[0].hp), (42, 56))

# ---------- what is known without a number on the screen
def traits(m, turn, hp=60, **more):
    e = foe(hp, 10, **more)
    c = Combat(50, 80, 0, 3, 3, turn, [], [e])
    TurnWatch().traits(c, [m])
    return e.statuses, c.statuses


check("Curl Up until it was hurt", [traits(monster(powers=[("Curl Up", 14)]), 2, hp)[0].get("Curl Up") for hp in (60, 50)], [14, None])
check("Burrowed: block from turn 3 on", [traits(mole, 3, block=b)[0].get("Burrowed") for b in (20, 0)], [1, None])
check("Constrict grows every other turn", [traits(snake, t)[1].get("Constrict") for t in (1, 2, 3, 4)], [None, 3, 3, 6])
check("Escape Artist counts down", [traits(monster(powers=[("Escape Artist", 5)]), t)[0]["Escape Artist"] for t in (1, 5)], [5, 1])

# ---------- the hand stays (Stable Serum)
f = world(one(monster(moves=[("A", 0, []), ("B", 0, [])]), 200), hand=["Defend", "Wall"])
f.keeping, sizes = 2, []
for _ in range(3):
    f.end_turn()
    sizes.append(len(f.hand))
check("the hand stays twice, then it goes", sizes, [7, 10, 5])
f = world(one(monster(moves=[("A", 0, []), ("B", 0, [])]), 200), hand=["Defend"])
f.relics, sizes = rules(["Ringing Triangle"]), []
for _ in range(2):
    f.end_turn()
    sizes.append(len(f.hand))
check("Ringing Triangle: after the first turn only", sizes, [6, 5])
tw = TurnWatch()
c = Combat(50, 80, 0, 3, 3, 4, [], [foe(60)])
tw.see(c)
tw.drunk("Stable Serum")
got = []
for tw.turn in (4, 5, 6):
    c.statuses = {}
    tw.retains(c)
    got.append(c.statuses.get("Retain Hand"))
check("Stable Serum counts down by itself", got, [2, 1, None])
c = Combat(50, 80, 0, 3, 3, 3, [card("Strike"), card("Wall")], [foe(200)], statuses={"Retain Hand": 2})
told = ["RETAIN:" in brain.fight_prompt(c, [], ["x"], []) for c.statuses in ({"Retain Hand": 2}, {})]
check("Qwen4 is told that the hand stays", told, [True, False])

# ---------- the numbers on the cards (from the runs' logs, 2026-12-23)
c = Combat(50, 80, 0, 3, 3, 3, [Card("Strike", 1, 0, 0, effects_for("Strike", "Deal 14 damage.", "Attack")) for _ in range(2)],
           [foe(200)], statuses={"Vigor": 8})
check("Vigor: only the first Attack has it", plan_turn(c).why.split(",")[0], "deal 20")
DECK = [DeckCard("Strike", "Attack", "Deal 6 damage.", None)] * 3
f = la.from_screen(c, DECK, [set()], [""], random.Random(1))
f.play(0, 0)
f.play(0, 0)
check("in the turns ahead too", 200 - f.foes[0].hp, 20)
c = Combat(50, 80, 0, 3, 3, 3, [Card("Strike", 1, 0, 0, effects_for("Strike", "Deal 10 damage.", "Attack"))], [foe(200)],
           statuses={"Strength": 2})
f = la.from_screen(c, DECK, [set()], [""], random.Random(1))
f.play(0, 0)
check("an enchanted card does what it says", 200 - f.foes[0].hp, 10)
PERFECT = "Deal 6 damage. Deals 2 additional damage for ALL your cards containing \u201cStrike\u201d."
real, la.cx.card = la.cx.card, lambda n: {"type": "attack", "text": PERFECT, "cost": 2} if n == "Perfected Strike" else None
f = la.from_screen(c, DECK + [DeckCard("Perfected Strike", "Attack", PERFECT, 2)], [set()], [""], random.Random(1))
la.cx.card = real
check("Perfected Strike counts the deck", f.rules["Perfected Strike"].effects.damage, 14)

# ---------- Living Fog's Gas Bomb, which is not read (runs 17 to 23)
FOG = {"id": "living_fog", "moves": []}
got = []
for turn, more in ((1, []), (2, []), (3, []), (4, []), (5, []), (3, [Enemy(7, 7, 0.8, 0.7)])):
    c = Combat(50, 80, 0, 1, 3, turn, [card("Strike"), card("Wall")], [foe(60, 8), *more])
    TurnWatch().traits(c, [FOG, None][:len(c.enemies)])
    got.append(c.gas)
check("a Gas Bomb explodes on turns 3, 5, ..., unless it was read", got, [0, 0, 8, 0, 8, 0])
c = Combat(50, 80, 0, 0, 3, 3, [], [foe(60, 8)], gas=8)
check("it is counted", "take 16 of" in plan_turn(c).why, True)
check("Qwen4 is told", ["GAS BOMB:" in brain.fight_prompt(x, [], ["x"], []) for x in (c, Combat(50, 80, 0, 0, 3, 3, [], [foe(60, 8)]))],
      [True, False])
f = la.from_screen(c, [], [set()], [""], random.Random(1))
f.end_turn()
check("in the turns ahead too, once", (f.hp, f.gas), (34, 0))
f = world(one(monster(moves=[(la.BLOAT, 5, [])]), 60))
f.end_turn()
check("Bloat brings the next one", f.gas, 8)
bomb = monster(moves=[(la.EXPLODES, 8, [])])
f = world(la.Foe(None, 200, 200), one(bomb, 7))
f.foes[0].asleep = 9
f.end_turn()
f.end_turn()
check("a bomb that was read explodes once", (f.hp, f.foes[1].hp), (42, 0))

print(f"test_normals: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
