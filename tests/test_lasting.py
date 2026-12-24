"""Powers that change what other cards do: Corruption, Feel No Pain, Dark Embrace, Cruelty, Rupture, Inferno, Vicious, and
the cards that count Vulnerable (run: python -m tests.test_lasting)."""

import random

from stsbot import lookahead as la
from stsbot.cards import effects_for, parse
from stsbot.lasting import in_play, powers_of
from stsbot.planner import Action, plan_turn
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


TEXT = {"Strike": (1, "Attack", "Deal 6 damage."), "Defend": (1, "Skill", "Gain 5 Block."),
        "Corruption": (3, "Power", "Skills cost 0 Energy. Whenever you play a Skill, Exhaust it."),
        "Feel No Pain": (1, "Power", "Whenever a card is Exhausted, gain 3 Block."),
        "Dark Embrace": (2, "Power", "Whenever a card is Exhausted, draw 1 card."),
        "Cruelty": (1, "Power", "Vulnerable enemies take an additional 25% damage."),
        "Rupture": (1, "Power", "Whenever you lose HP on your turn, gain 1 Strength."),
        "Inferno": (1, "Power", "At the start of your turn, lose 1 HP. Whenever you lose HP on your turn, deal 6 damage to ALL enemies."),
        "Vicious": (1, "Power", "Whenever you apply Vulnerable, draw 1 card."),
        "Dominate": (1, "Skill", "Gain 1 Strength for each Vulnerable on the enemy. Exhaust."),
        "Bully": (0, "Attack", "Deal 4 damage. Deals 2 additional damage for each Vulnerable on the enemy."),
        "Tremble": (1, "Skill", "Apply 2 Vulnerable. Exhaust."),
        "Bloodletting": (0, "Skill", "Lose 3 HP. Gain 2 Energy."),
        "True Grit": (1, "Skill", "Gain 7 Block. Exhaust 1 card at random."),
        "Twin Strike": (1, "Attack", "Deal 5 damage twice.")}


def cards(*names):
    return [Card(n, TEXT[n][0], 0.4, 0.82, effects_for(n, TEXT[n][2], TEXT[n][1])) for n in names]


def fight(names, hp=200, damage=0, energy=3, me=None, **statuses):
    return Combat(50, 80, 0, energy, 3, 3, cards(*names), [Enemy(hp, 250, 0.7, 0.7, damage, 1, statuses=statuses)], statuses=me or {})


def played(c):
    return [c.hand[a.card].name for a in plan_turn(c).actions]


def world(names, hp=200, powers=None, draw=(), vulnerable=0):
    rules = {n: la.CardRule(parse(t, k), c, exhausts="Exhaust." in t, powers=powers_of(t) if k == "Power" else ())
             for n, (c, k, t) in TEXT.items()}
    f = la.Fight(rules, [la.Foe(None, hp, hp)], random.Random(1), 50, 80, list(draw))
    f.hand, f.powers, f.foes[0].vuln = list(names), dict(powers or {}), vulnerable
    return f


# ---------- what is read
check("Corruption's text", powers_of(TEXT["Corruption"][2]), (("corrupt", 1),))
check("Inferno's text", powers_of(TEXT["Inferno"][2]), (("inferno", 6),))
check("the icons", in_play({"Cruelty": 50, "Corruption": 0, "Strength": 3}), {"corrupt": 1, "cruel": 50})
check("Cruelty's number not read", in_play({"Cruelty": 1}), {"cruel": 25})
e = parse(TEXT["Dominate"][2], "Skill")
check("Dominate gives no flat Strength", (e.strength, e.vuln_strength, e.needs_target, e.known), (0, 1, True, True))
check("Bully", (parse(TEXT["Bully"][2], "Attack").damage, parse(TEXT["Bully"][2], "Attack").vuln_damage), (4, 2))
check("Inflame is as before", parse("Gain 2 Strength.", "Power").strength, 2)

# ---------- the planner, this turn
c = fight(["Dominate", "Tremble", "Twin Strike"])
check("Vulnerable, then Dominate, then the attack", played(c), ["Tremble", "Dominate", "Twin Strike"])
check("Dominate alone is worth nothing", "Dominate" in played(fight(["Dominate", "Strike"], energy=1)), False)
check("Bully counts the Vulnerable: 8 x 1.5 kills", "kill 1" in plan_turn(fight(["Bully"], hp=12, Vulnerable=2)).why, True)
check("and not without it", "kill 1" in plan_turn(fight(["Bully"], hp=12)).why, False)
check("Cruelty: 6 x 1.75 kills 10", "kill 1" in plan_turn(fight(["Strike"], hp=10, me={"Cruelty": 25}, Vulnerable=1)).why, True)
check("without it 6 x 1.5 does not", "kill 1" in plan_turn(fight(["Strike"], hp=10, Vulnerable=1)).why, False)
c = fight(["Corruption", "Defend", "Defend", "Defend"], damage=15)
check("Corruption makes the Skills in hand free", sorted(played(c)), ["Corruption", "Defend", "Defend", "Defend"])
c = fight(["Defend", "Strike", "Strike", "Strike"], damage=8, me={"Corruption": 1, "Feel No Pain": 3})
p = plan_turn(c)
check("with both in play a Defend is free and gives 8", (len(p.actions), "take 0 of 8" in p.why), (4, True))
check("Rupture before the HP is paid", played(fight(["Bloodletting", "Rupture", "Twin Strike"], hp=12, damage=30, energy=1)),
      ["Rupture", "Bloodletting", "Twin Strike"])
check("Inferno hits when HP is paid", "deal 6" in plan_turn(fight(["Bloodletting"], hp=6, damage=20, me={"Inferno": 6})).why, True)

# ---------- the simulator
f = world(["Defend"], powers={"corrupt": 1, "ash": 3})
f.energy = 0
check("a Skill costs nothing under Corruption", f.cost(f.rules["Defend"]), 0)
f.play(0, None)
check("it is exhausted, for block", (f.block, f.discard, f.energy), (8, [], 0))
check("an Attack still costs", f.cost(f.rules["Strike"]), 1)
f = world(["Tremble"], powers={"embrace": 1, "vicious": 1}, draw=["Strike", "Strike", "Strike"])
check("Dark Embrace and Vicious draw", (f.play(0, 0), len(f.hand)), (True, 2))
f = world(["Dominate"], vulnerable=5)
f.play(0, 0)
check("Dominate takes the Strength from the enemy's Vulnerable", f.strength, 5)
f = world(["Strike"], powers={"cruel": 25}, vulnerable=1)
f.play(0, 0)
check("Cruelty in the simulator", f.foes[0].hp, 190)
f = world(["Bloodletting"], powers={"rupture": 1, "inferno": 6})
f.play(0, None)
check("Rupture and Inferno act on HP paid", (f.hp, f.strength, f.foes[0].hp), (47, 1, 194))
f = world([], powers={"rupture": 1, "inferno": 6, "mantle": 8}, draw=["Strike"] * 9)
f.start_turn()
check("and on both losses at the start of a turn", (f.hp, f.strength, f.foes[0].hp, f.block), (48, 2, 188, 8))
f = world(["True Grit", "Strike"], powers={"ash": 3})
f.play(0, None)
check("True Grit exhausts a card of the hand", (f.hand, f.block), ([], 10))
f = world(["True Grit", "Strike"])
f.follow(la.Plan([Action(0, None), Action(1, 0)], 0, "", block_after=0))
check("a plan whose next card was exhausted stops there", f.foes[0].hp, 200)
a, b = world([], powers={"corrupt": 1}, draw=["Defend"] * 6 + ["Strike"] * 6), world([], draw=["Defend"] * 6 + ["Strike"] * 6)
check("Corruption is worth something for the rest of the fight", la.still_to_come(a) < la.still_to_come(b), True)
a = world([], powers={"rupture": 1}, draw=["Strike"] * 9)
b = world([], powers={"rupture": 1}, draw=["Strike"] * 6 + ["Bloodletting"] * 3)
check("Rupture only with ways to lose HP", la.still_to_come(b) < la.still_to_come(a), True)

# ---------- the time limit
import time
from stsbot.draft import DeckCard
f = world(["Strike"], draw=["Strike"] * 9)
check("playing on stops when the time is up", la.play_on(f, la.Plan([], 0, "", block_after=0), random.Random(1), time.time() - 1), None)
c, real, calls = fight(["Strike", "Defend", "Twin Strike"], damage=12), la.play_on, []


def slow(start, plan, rng, end=None):
    calls.append(end)
    return None if end is not None and len(calls) % 2 == 0 else real(start, plan, rng)


la.play_on = slow
try:
    o = []
    plan_turn(c, o)
    out = la.ranked(c, o, [DeckCard(n, TEXT[n][1], TEXT[n][2], 1) for n in ("Strike", "Defend", "Twin Strike") * 3], [set()], [""])
finally:
    la.play_on = real
check("the first round is always finished, a later one may be cut short", (calls[0], calls[-1] is None, bool(out[0].ahead)), (None, False, True))

lost = []
for n in (6, 9, 15, 18):
    f = world([], powers={"inferno": n}, draw=["Strike"] * 9)
    was = f.hp
    f.start_turn()
    lost.append(was - f.hp)
check("each Inferno in play costs 1 HP at the start of the turn", lost, [1, 1, 2, 2])

print(f"test_lasting: {passed} passed, {failed} failed")
raise SystemExit(1 if failed else 0)
