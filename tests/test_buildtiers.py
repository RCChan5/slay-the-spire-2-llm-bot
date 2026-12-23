"""Card tiers for the build a run has committed to, and cards the list does not have (run: python -m tests.test_buildtiers).
Uses made-up lists, so it needs nothing from context/."""

import sys
from types import SimpleNamespace

from stsbot import brain, context as cx, ideas
from stsbot.draft import Deck, DeckCard, choose, value
from stsbot.shop import Shop, ShopCard, ShopRun, plan
from tools import pickreplay

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def entry(name, cost, kind, text):
    return {"id": name.lower().replace(" ", "_"), "name": name, "type": kind, "cost": cost, "cost_upgraded": cost, "text": text,
            "text_upgraded": text}


CARDS = [entry("Body Slam", 1, "attack", "Deal damage equal to your Block."), entry("Inflame", 1, "power", "Gain 2 Strength."),
         entry("Barricade", 3, "power", "Block is not removed at the start of your turn."),
         entry("Glaze", 1, "skill", "Draw 1 card.")]
real = cx._data, cx._build_tiers, cx._pick_rates, cx.find_build, cx.build_cards, cx.build_guide, brain.rules_for, set(ideas.off)
load, cx._load = cx._load, lambda name: {"tiers": {"S": 7.8, "A": 6.3}, "builds": ["Strike", "Exhaust"], "cards": {"Anger": [8.1, 3.0]}}
real[1].cache_clear()
check("the file: one value per build", real[1](), {"Strike": {"Anger": ("S", 8.1)}, "Exhaust": {"Anger": ("D", 3.0)}})
cx._load = lambda name: {}
real[1].cache_clear()
check("no file: no lists", real[1](), {})
cx._load = load
real[1].cache_clear()
cx._data = lambda: ({cx._norm(c["name"]): c for c in CARDS}, {"body_slam": "D", "inflame": "S"}, {}, {}, "")
cx._pick_rates = dict
cx.find_build = lambda b: b if b in ("Barricade", "Strength", "Whirlwind") else None
cx.build_cards = lambda build, heading="Key cards": frozenset({"Barricade"})
cx.build_guide = lambda build: f"# {build}"
brain.rules_for = lambda *a: []
cx._build_tiers = lambda: {"Barricade": {"Body Slam": ["S", 9.0], "Inflame": ["D", 2.2], "Barricade": ["S", 9.5]},
                           "Whirlwind": {"Inflame": ["A", 7.0], "Body Slam": ["D", 2.0]}}

SLAM = SimpleNamespace(name="Body Slam", cost=1, kind="Attack", text="Deal damage equal to your Block.")
INFLAME = SimpleNamespace(name="Inflame", cost=1, kind="Power", text="Gain 2 Strength.")
BLAZE = SimpleNamespace(name="Blaze", cost=1, kind="Attack", text="Deal 12 damage to ALL enemies. Gain 6 Block.")
deck = Deck.starter()
deck.cards.append(DeckCard("Barricade", "Power", "Block is not removed at the start of your turn.", 3))


def offered(build, floor, offers=(SLAM, INFLAME)):
    p = brain.pick_prompt(list(offers), deck, 12, build, floor, True, 60, 80)
    return p.split("Offered cards:")[-1]


def picked(build, floor):
    c = choose([SLAM, INFLAME], deck, 12, tiers_of=cx.tier_list(build, floor))
    return None if c.pick is None else ["Body Slam", "Inflame"][c.pick]


def bought(build, floor):
    shop = Shop([ShopCard(o.name, o.cost, o.kind, o.text, 60) for o in (SLAM, INFLAME)])
    return [b.name for b in plan(shop, ShopRun(200, deck, 60, 80, 12, build, floor)).buys]


# ---------- the switch and the commitment
ideas.off.add("buildtiers")
check("off: no list", cx.tier_list("Barricade", 6), None)
check("off: the general tier", "tier D. Deal" in offered("Barricade", 6), True)
ideas.off.discard("buildtiers")
check("no build picked yet: no list", cx.tier_list("Barricade", None), None)
check("flexible: no list", cx.tier_list("flexible", 6), None)
check("a build without a list", cx.tier_list("Strength", 6), None)
check("not picked yet: the general tier", "tier D. Deal" in offered("Barricade", None), True)
check("a build without a list: the general tier", "tier S. Gain" in offered("Strength", 6), True)

# ---------- the same offer in two builds
check("the build's own tiers are shown", ("tier S for Barricade" in offered("Barricade", 6), "tier D for Barricade" in offered("Barricade", 6)),
      (True, True))
check("and explained", "Tier S for Barricade" in offered("Barricade", 6), True)
check("the rules take Body Slam in Barricade", picked("Barricade", 6), "Body Slam")
check("and Inflame in Whirlwind", picked("Whirlwind", 6), "Inflame")
check("the shop buys Body Slam in Barricade", bought("Barricade", 6), ["Body Slam"])
check("and Inflame in Whirlwind", bought("Whirlwind", 6), ["Inflame"])
v, why = value("Body Slam", 1, "Attack", SLAM.text, deck, 12, {}, committed="block", tiers_of="Barricade")
check("no build bonus on top of the build's list", (v, any("key card" in w for w in why)), (9.0, False))
check("an X cost from the card list", value("Whirlwind", "X", "Attack", "Deal 5 damage to ALL enemies X times.", deck, 12, {})[0] > 0, True)
check("an upgraded card is worth more", value("Body Slam+", 0, "Attack", SLAM.text, deck, 12, {}, tiers_of="Barricade")[0], 9.8)

# ---------- a card the list does not have
check("new although its name is close to a known one", cx.is_new("Blaze", BLAZE.text), True)
check("a misread name is not new", cx.is_new("Gleze", "Draw 1 card."), False)
check("an upgraded known card is not new", cx.is_new("Body Slam+", "anything at all here"), False)
new = offered("Barricade", 6, (BLAZE, SLAM))
check("Qwen4 gets its text from the screen", "- Blaze: cost 1, Attack. Deal 12 damage to ALL enemies. Gain 6 Block. [new card, not rated]" in new, True)
check("and is told how to judge it", brain.NEW_CARD_HINT in new, True)
check("no such hint for known cards", brain.NEW_CARD_HINT in offered("Barricade", 6), False)
check("the rules value it by its text", value("Blaze", 1, "Attack", BLAZE.text, deck, 12, {})[0] > 5, True)
unread = SimpleNamespace(name="Outrage", cost=None, kind="", text="")
check("nothing read but the name", "Outrage: cost not read, ?. (text not read) [new card" in offered("Barricade", 6, (unread,)), True)

# ---------- the replay asks exactly the bot's question
ideas.off.add("buildtiers")
before, late, early = (brain.pick_prompt([SLAM, INFLAME], deck, 12, b, f, True, 60, 80)
                       for b, f in (("Barricade", 6), ("Strength", 6), ("Barricade", None)))
ideas.off.discard("buildtiers")
after = brain.pick_prompt([SLAM, INFLAME], deck, 12, "Barricade", 6, True, 60, 80)
check("same question", pickreplay.with_build_tiers(before), after)
check("only offers with a build picked and a list for it",
      pickreplay.questions([{"kind": "card pick, floor 12", "prompt": p} for p in (before, late, early)], builds=True), [before])
row = {"build": "Barricade", "offers": ["Body Slam", "Inflame"], "plain": "Inflame", "again": "Inflame", "builds": "Body Slam",
       "builds_why": "x"}
check("the change is told", "Inflame (D) -> Body Slam (S): x" in pickreplay.builds_summary([row]), True)

cx._data, cx._build_tiers, cx._pick_rates, cx.find_build, cx.build_cards, cx.build_guide, brain.rules_for, off = real
ideas.off.clear()
ideas.off.update(off)
print(f"test_buildtiers: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
