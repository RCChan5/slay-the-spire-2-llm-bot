"""Relics in this turn's plan and in the turns played ahead (run: python -m tests.test_relicrules)."""

import random

from stsbot import lookahead as la
from stsbot.cards import effects_for
from stsbot.planner import plan_turn
from stsbot.relicrules import NONE, RELICS, rules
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


TEXTS = {"Strike": ("Attack", "Deal 6 damage."), "Defend": ("Skill", "Gain 5 Block."),
         "Inflame": ("Power", "Gain 2 Strength."), "Bash": ("Attack", "Deal 8 damage. Apply 2 Vulnerable.")}
COST = {"Bash": 2}


def card(name):
    kind, text = TEXTS[name]
    return Card(name, COST.get(name, 1), 0.4, 0.82, effects_for(name, text, kind))


def plan(relics, cards, energy=3, damage=0, hits=1, foe=100, block=0, turn=3, **more):
    c = Combat(60, 80, block, energy, 3, turn, [card(n) for n in cards], [Enemy(foe, 100, 0.7, 0.7, damage, hits)],
               relics=rules(relics), **more)
    p = plan_turn(c)
    return [c.hand[a.card].name for a in p.actions], p


def fight(relics, hand=(), draw=("Strike",) * 10, foes=1, start=False):
    f = la.Fight({n: la.CardRule(effects_for(n, t, k), COST.get(n, 1)) for n, (k, t) in TEXTS.items()},
                 [la.Foe(None, 100, 100) for _ in range(foes)], random.Random(1), 60, 80, list(draw))
    f.relics, f.hand = rules(relics), list(hand)
    if start:
        f.start_turn()
    return f


def turns(relics, n, **more):
    """The fight at the start of turn n, with nothing played."""
    f = fight(relics, start=True, **more)
    while f.turn < n:
        f.end_turn()
    return f


check("relics that do nothing in a fight", rules(["Burning Blood", "Vajra"]) is NONE, True)
check("two relics add up", rules(["Kunai", "Shuriken"]).third_attack, ("dexterity", "strength"))
check("every entry can be built", all(rules([n]) is not NONE for n in RELICS), True)

# ---------- this turn
_, p = plan(["Orichalcum"], ["Strike"], 1, damage=10)
check("Orichalcum: 6 block without a block card", (p.block_after, "take 4 of 10" in p.why), (6, True))
check("Orichalcum: a Defend for 5 is worse than none", plan(["Orichalcum"], ["Defend"], 1, damage=10)[0], [])
check("without it the Defend is played", plan([], ["Defend"], 1, damage=10)[0], ["Defend"])
check("Kusarigama: the third Attack deals 6 more", "deal 24" in plan(["Kusarigama"], ["Strike"] * 3)[1].why, True)
check("two Attacks were played before", "deal 12" in plan(["Kusarigama"], ["Strike"], 1, attacks=2)[1].why, True)
check("Ornamental Fan", plan(["Ornamental Fan"], ["Strike"] * 3, damage=9)[1].block_after, 4)
check("Shuriken: the fourth Strike has 1 more", "deal 25" in plan(["Shuriken"], ["Strike"] * 4, 4)[1].why, True)
c, p = plan(["Kunai"], ["Strike", "Strike", "Strike", "Defend"], 4, damage=20)
check("Kunai: the Defend after three Attacks gives 6", (c[-1], p.block_after), ("Defend", 6))
check("Ripple Basin: no Attack", plan(["Ripple Basin"], ["Defend"], 1, damage=9)[1].block_after, 9)
check("Ripple Basin: an Attack was played before", plan(["Ripple Basin"], ["Defend"], 1, damage=9, attacks=1)[1].block_after, 5)
check("Cloak Clasp", plan(["Cloak Clasp"], ["Defend"] * 3, 1, damage=20)[1].block_after, 7)
check("Velvet Choker", len(plan(["Velvet Choker"], ["Strike"] * 3, played=4)[0]), 2)
check("Beating Remnant", "take 20 of 35" in plan(["Beating Remnant"], ["Strike"], 1, damage=35)[1].why, True)
check("Paper Phrog", "deal 18" in plan(["Paper Phrog"], ["Bash", "Strike"])[1].why, True)
check("Screaming Flagon", "deal 26" in plan(["Screaming Flagon"], ["Strike"], 1)[1].why, True)
check("Stone Calendar", "deal 58" in plan(["Stone Calendar"], ["Strike"], 1, turn=7)[1].why, True)
check("Intimidating Helmet", plan(["Intimidating Helmet"], ["Bash"], 2, damage=9)[1].block_after, 4)
check("Permafrost: only the first Power", [plan(["Permafrost"], ["Inflame"], 1, damage=9, powers=n)[1].block_after for n in (0, 1)],
      [7, 0])

check("Tungsten Rod: 1 less", "take 19 of 20" in plan(["Tungsten Rod"], ["Strike"], 1, damage=20)[1].why, True)
TEXTS["Bloodletting"] = ("Skill", "Lose 3 HP. Gain 2 Energy.")
COST["Bloodletting"] = 0
check("Demon Tongue: the first HP paid come back",
      ["Bloodletting" in plan(["Demon Tongue"], ["Bloodletting", "Strike"], 0, hurt=x)[0] for x in (False, True)], [True, False])

# ---------- the turns after it
check("Candelabra", [turns(["Candelabra"], n).energy for n in (1, 2, 3)], [3, 5, 3])
f = fight(["Diamond Diadem"], start=True)
f.foes[0].shown, f.block, kept = (0, 1), 20, []
for _ in range(2):
    f.end_turn()
    kept.append((f.turn, f.block))
    f.foes[0].shown = (0, 1)
check("Diamond Diadem: block stays for turn 2 only", kept, [(2, 20), (3, 0)])
check("Captain's Wheel", turns(["Captain's Wheel"], 3).block, 18)
check("Sai", turns(["Sai"], 2).block, 7)
check("Happy Flower", [turns(["Happy Flower"], n).energy for n in (2, 3, 4)], [3, 4, 3])
check("Pael's Blood", len(turns(["Pael's Blood"], 1).hand), 6)
check("Mercury Hourglass on two enemies", [f.hp for f in turns(["Mercury Hourglass"], 2, foes=2).foes], [94, 94])
check("Ice Cream: the energy stays", turns(["Ice Cream"], 2).energy, 6)
check("Pael's Tears", turns(["Pael's Tears"], 2).energy, 5)
check("Art of War", turns(["Art of War"], 2).energy, 4)
check("Pocketwatch", len(turns(["Pocketwatch"], 2, draw=["Strike"] * 20).hand), 8)
check("Runic Pyramid", len(turns(["Runic Pyramid"], 2).hand), 10)
f = fight(["Sturdy Clamp"], ["Defend"] * 3)
for _ in range(3):
    f.play(0, None)
f.end_turn()
check("Sturdy Clamp keeps 10", f.block, 10)
f = fight(["Kusarigama"], ["Strike"] * 3)
for _ in range(3):
    f.play(0, 0)
check("Kusarigama, played on", f.foes[0].hp, 76)
f = fight(["Beating Remnant"])
f.foes[0].shown = (30, 1)
f.end_turn()
check("Beating Remnant, played on", f.hp, 40)
f = fight(["Strike Dummy"], ["Strike"])
f.play(0, 0)
check("Strike Dummy, played on", f.foes[0].hp, 91)

# ---------- counting
w, c = TurnWatch(), Combat(60, 80, 0, 3, 3, 1, [card("Strike"), card("Defend"), card("Inflame")], [])
w.see(c)
for i in range(3):
    w.played(c, i)
check("what was played is counted", (w.kinds, w.powers, w.cards), ({"Attack": 1, "Skill": 1}, 1, 3))
w.end_turn(c)
w.see(Combat(60, 80, 0, 3, 3, 2, [card("Strike")], []))
check("the Powers stay, the rest starts again", (w.kinds, w.powers, w.cards), ({"Attack": 0, "Skill": 0}, 1, 0))

print(f"{passed} passed, {failed} failed")
raise SystemExit(1 if failed else 0)
