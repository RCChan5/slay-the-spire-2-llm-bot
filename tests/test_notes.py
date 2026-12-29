"""The notes Qwen4 gets about the current fight and run, on made-up fights (run: python -m tests.test_notes)."""

import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from stsbot import brain, llm, pathplan
from stsbot import run as runmod
from stsbot import shop as sh
from stsbot.cards import effects_for
from stsbot.draft import Deck
from stsbot.notes import FIGHT_CHARS, RUN_CHARS, Notes
from stsbot.planner import plan_turn
from stsbot.potions import make_potion
from stsbot.run import Run, TopBar
from stsbot.screen import Card, Combat, Enemy

runmod.RUN_FILE = Path(tempfile.mkdtemp()) / "run.json"
passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def has(what, lines, *parts):
    text = "\n".join(lines)
    check(what + f" in {text!r}", [p for p in parts if p not in text], [])


def look(turn, hp, foes, block=0):
    """foes: (hp, max hp, attack)"""
    strike = Card("Strike", 1, 0.4, 0.82)
    strike.effects = effects_for("Strike", "Deal 6 damage.", "Attack")
    return Combat(hp, 80, block, 3, 3, turn, [strike],
                  [Enemy(h, m, 0.6 + 0.1 * i, 0.7, a, 1, intent_attack=bool(a)) for i, (h, m, a) in enumerate(foes)])


def fight(n, floor, names, hps, kind="normal", max_hp=40):
    """A whole fight, HP at the start of each turn and after the last."""
    for t, hp in enumerate(hps[:-1], 1):
        n.see_fight(look(t, hp, [(20, max_hp + i, 0) for i in range(len(names))]), names, floor, kind)
        n.turn_ended(t)
    return n.end_fight(hps[-1])


# ---------- one fight
n = Notes()
check("no notes at the start", (n.fight_lines(), n.run_lines()), ([], []))
two = ["Nibbit", "Fogmog"]
n.see_fight(look(1, 70, [(40, 40, 12), (30, 30, 0)]), two, 5, "normal")
check("the first question of the first fight has none", n.fight_lines(), [])
n.played(1, "Bash -> enemy 1")
n.see_fight(look(1, 70, [(32, 40, 12), (30, 30, 0)]), two, 5, "normal")
has("asked again in the same turn: what was played", n.fight_lines(), "This turn you already played: Bash -> enemy 1.")
n.played(1, "Defend")
n.see_fight(look(1, 70, [(32, 40, 12), (30, 30, 0)], block=5), two, 5, "normal")
n.turn_ended(1)
n.see_fight(look(1, 63, [(32, 40, 12), (30, 30, 0)]), two, 5, "normal")  # a look while the enemies act
n.see_fight(look(2, 63, [(32, 40, 0), (30, 30, 9)]), two, 5, "normal")
has("next turn: plays, attacks and HP lost", n.fight_lines(),
    "Turn 1: played Bash -> enemy 1, Defend; then attacked: Nibbit for 12; lost 7 HP in the enemy turn.",
    "This fight has cost 7 HP so far.")
n.turn_ended(2)
n.see_fight(look(3, 40, [(32, 40, 5), (30, 30, 5)]), two, 5, "normal")
text = "\n".join(n.fight_lines())
check("an attack that does not fit the HP lost is left out", ("lost 23 HP" in text, "Fogmog for 9" in text), (True, False))
check("newest turn first", text.index("Turn 2") < text.index("Turn 1"), True)

# ---------- misreads, restarts, new fights
n.see_fight(look(1, 40, [(32, 40, 5), (30, 30, 5)]), two, 5, "normal")
check("turn 1 again on the same floor: the fight was loaded again", (len(n.fight["turns"]), n.fights), (1, []))
for t in range(1, 13):
    n.see_fight(look(t, 70 - t, [(32, 40, 5)]), two, 5, "normal")
n.see_fight(look(1, 58, [(32, 40, 5)]), two, 5, "normal")
check("turn 12 read once as 1 changes nothing", n.fight["turns"][-1]["turn"], 12)
n.see_fight(look(12, 58, [(32, 40, 5)]), two, 5, "normal")
n.see_fight(look(17, 58, [(32, 40, 5)]), two, 5, "normal")
for _ in range(2):
    n.see_fight(look(12, 58, [(32, 40, 5)]), two, 5, "normal")
check("a turn read too high is put right", n.fight["turns"][-1]["turn"], 12)
n.see_fight(look(12, 58, [(32, 40, 5)]), two, 6, "normal")
check("a floor number that comes late is the same fight", (n.fights, n.fight["floor"]), ([], 6))
n.see_fight(look(0, 58, [(32, 40, 5)]), two, 6, "normal")
check("no turn number: no note", n.fight["turns"][-1]["turn"], 12)
n.end_fight(64)
n.see_fight(look(12, 58, [(32, 40, 5)]), two, 6, "normal")
check("a screen between that was not the end: the fight goes on", (n.fight["over"], n.fights), (False, []))
n.end_fight(64)
n.see_fight(look(1, 64, [(20, 25, 5)]), ["Slime"], 7, "normal")
check("the next fight", (len(n.fights), n.fight["names"]), (1, ["Slime"]))

# ---------- the run
n = Notes()
check("the end of a fight in one line; healing after it does not count",
      fight(n, 2, ["Nibbit"], [80, 74, 74, 80]), "Floor 2, Nibbit: lost 6 HP in 3 turns, 6 of it on turn 1")
check("only once", n.end_fight(80), "")
fight(n, 3, ["Slime"], [80, 78, 78], max_hp=20)
fight(n, 4, ["Nibbit", "Nibbit", "Fogmog"], [78, 60, 50, 50], max_hp=50)
fight(n, 6, ["Fogmog", "Slime"], [50, 40, 40], max_hp=60)
fight(n, 8, ["Big Guard"], [40, 35, 35], "elite", max_hp=120)
has("patterns over the run", n.run_lines(), "5 fights so far cost 51 HP: against one enemy 4 each (2), "
    "against groups 19 each (2), elites 5 each (1).", "Floor 8, Big Guard (elite): lost 5 HP",
    "Floor 4, 2x Nibbit, Fogmog: lost 28 HP in 3 turns, 18 of it on turn 1")
n.pick(8, "Whirlwind", ["Whirlwind", "Clash"], "the deck has no damage to all enemies")
n.pick(8, "Whirlwind", ["Whirlwind", "Clash"], "the deck has no damage to all enemies")
n.pick(9, None, ["Clash", "Havoc"], "off-build")
n.choice(9, "bought Anchor")
check("a click repeated is one pick", len(n.picks), 2)
has("picks and choices", n.run_lines(), "Floor 9 cards: skipped Clash, Havoc (off-build).",
    "Floor 8 cards: took Whirlwind over Clash (the deck has no damage to all enemies).", "Floor 9: bought Anchor.")
n.see_fight(look(1, 35, [(40, 41, 12)]), ["Nibbit"], 10, "normal")
has("an enemy met before", n.fight_lines(), "Met before: Floor 4", "Met before: Floor 2")
for floor in range(11, 60):
    fight(n, floor, ["A Very Long Enemy Name", "Another Very Long Enemy Name"], [60, 50, 40, 30], max_hp=floor * 10)
    n.pick(floor, "Whirlwind", ["Whirlwind", "Perfected Strike", "Infernal Blade"], "long words " * 30)
for t in range(1, 30):
    n.see_fight(look(t, 60, [(40, 999, 12)] * 4), ["A Very Long Enemy Name"] * 4, 61, "boss")
    for _ in range(8):
        n.played(t, "Perfected Strike -> enemy 1")
check("a long run and fight stay short", (len("\n".join(n.run_lines())) <= RUN_CHARS + 20,
                                          len("\n".join(n.fight_lines())) <= FIGHT_CHARS + 20), (True, True))
check("and are never empty then", (len(n.run_lines()) > 3, len(n.fight_lines()) > 2), (True, True))

# ---------- saved with the run, cleared by a new one
r = Run(floor=9, notes=n)
r.save()
check("a restart keeps the notes", Run.load().notes.to_json(), json.loads(json.dumps(n.to_json())))
r.new_run()
check("a new run starts without", (r.notes.run_lines(), Run.load().notes.run_lines()), ([], []))
r = Run(floor=9, notes=n)
r.see(TopBar(hp=80, max_hp=80, floor=1, deck_count=10))
check("also when only the floor tells", r.notes.run_lines(), [])
old = json.loads(runmod.RUN_FILE.read_text())
del old["notes"]
runmod.RUN_FILE.write_text(json.dumps(old))
check("a run saved before there were notes loads", (Run.load().floor, Run.load().notes.run_lines()), (1, []))

# ---------- every question carries them
asked = []


def fake_ask(system, user, model=None, kind="", options=None, images=None, careful=False, quick=False):
    llm.last.update(seconds=0.0, error="", raw="")
    asked.append(user)
    return None


llm.ask = fake_ask
MARK = ["", "Notes: the mark"]
deck = Deck.starter()
c = look(1, 60, [(30, 30, 5)])
opts: list = []
plan = plan_turn(c, opts)
offer = [SimpleNamespace(name="Whirlwind", cost=1, kind="Attack", text="Deal 5 damage.")]
potion = make_potion(0, "Fire Potion", "Deal 20 damage.")
shop = sh.Shop([sh.ShopCard("Whirlwind", 1, "Attack", "Deal 5 damage to ALL enemies.", 50)],
               [sh.ShopItem("Anchor", "Start with 10 Block.", 50), sh.ShopItem("Lantern", "Gain 1 energy.", 50)])
route = SimpleNamespace(summary=lambda: "fight, campfire")
questions = {
    "fight": lambda k: brain.decide_fight(c, opts, ["Nibbit"], [], plan, notes=k),
    "card pick": lambda k: brain.decide_pick(offer, deck, 5, "flexible", None, True, 60, 80, 0, notes=k),
    "pile": lambda k: brain.decide_pile_pick("Choose", ["Strike", "Bash"], c, ["Nibbit"], 0, notes=k),
    "swap": lambda k: brain.decide_swap(potion, [potion], 60, 80, 5, "flexible", None, k),
    "deck select": lambda k: brain.decide_deck_select("Enchant", "", ["Strike"], deck, "flexible", 0, k),
    "event": lambda k: brain.decide_event("Well", "", [("A", "a"), ("B", "b")], deck, 5, "flexible", 60, 80, 9, 0, k),
    "relic": lambda k: brain.decide_relic([("Anchor", "x")], deck, 5, "flexible", None, 60, 80, notes=k),
    "shop": lambda k: brain.decide_shop(shop, sh.ShopRun(200, deck, 60, 80), k),
    "route": lambda k: pathplan.pick_route([route, route], SimpleNamespace(
        act=1, hp=60, max_hp=80, gold=9, strong=False, fights_done=0, elites_done=0), "a deck", k),
}
for name, q in questions.items():
    asked.clear()
    q(MARK)
    with_marks = list(asked)
    asked.clear()
    q([])
    check(f"{name}: the notes are in every question, and change nothing else",
          [a.replace("\n\nNotes: the mark", "", 1) for a in with_marks] == asked and all("the mark" in a for a in with_marks), True)
check("no room: the question goes without notes", brain.with_notes(["x" * brain.NOTES_ROOM], 1, MARK), ["x" * brain.NOTES_ROOM])

print(f"test_notes: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
