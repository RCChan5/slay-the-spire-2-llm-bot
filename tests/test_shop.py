"""Shop decisions on made-up shops, rules and LLM layer with a stand-in model (run: python -m tests.test_shop)."""

import sys

from stsbot import brain, llm
from stsbot.draft import Deck, DeckCard
from stsbot.shop import REMOVAL, Shop, ShopCard, ShopItem, ShopRun, plan, removal_target

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


FNP = ShopCard("Feel No Pain", 1, "Power", "Whenever a card is Exhausted, gain 3 Block.", 75)
DEMON = ShopCard("Demon Form", 3, "Power", "At the start of your turn, gain 2 Strength.", 75)
GRAPPLE = ShopCard("Grapple", 1, "Attack", "Deal 7 damage.", 50)
RELIC = ShopItem("Made-up Anchor", "Start each combat with 10 Block.", 150)
ASHES = ShopItem("Made-up Ashes", "Whenever you Exhaust a card, deal 3 damage to ALL enemies.", 150)
FIRE = ShopItem("Fire Potion", "Deal 20 damage.", 50)
BLOCK = ShopItem("Block Potion", "Gain 12 Block.", 50)
ODD = ShopItem("Liquid Memories", "Choose a card in your Discard Pile and return it to your Hand.", 50)


def exhaust_deck(ascension=0):
    d = Deck.starter(ascension=ascension)
    d.cards += [DeckCard("Corruption", "Power", "Skills cost 0. Whenever you play a Skill, Exhaust it.", 3),
                DeckCard("Dark Embrace", "Power", "Whenever a card is Exhausted, draw 1 card.", 2),
                DeckCard("Burning Pact", "Skill", "Exhaust 1 card. Draw 2 cards.", 1)]
    return d


def run(gold, deck=None, **kw):
    if deck is None:
        kw = {"build": "Exhaust / infinite", "committed_at": 6, **kw}
    return ShopRun(gold, deck or exhaust_deck(), kw.pop("hp", 70), 80, kw.pop("floor", 10), **kw)


def names(buys):
    return [b.name for b in buys]


# ---------- rules
full = Shop([FNP, DEMON, GRAPPLE], [RELIC, ASHES], [FIRE, BLOCK, ODD], 75)
check("too little gold: nothing", plan(full, run(40)).buys, [])
check("an empty shop: nothing", plan(Shop(), run(500)).buys, [])
for gold in range(0, 700, 25):
    p = plan(full, run(gold))
    if sum(b.price for b in p.buys) > gold:
        check(f"never over budget at {gold}", names(p.buys), "within gold")
check("a key card is bought", names(plan(Shop([FNP]), run(100)).buys), ["Feel No Pain"])
check("a price just over the gold", plan(Shop([FNP]), run(74)).buys, [])
check("a price of exactly the gold", names(plan(Shop([FNP]), run(75)).buys), ["Feel No Pain"])
check("another build's key card is left", plan(Shop([DEMON]), run(500)).buys, [])
check("the given build counts even when the deck does not show it yet",
      plan(Shop([DEMON]), run(500, Deck.starter(), build="Exhaust", committed_at=6)).buys, [])
check("the same card is bought for its own build",
      names(plan(Shop([DEMON]), run(500, Deck.starter(), build="Strength", committed_at=6)).buys), ["Demon Form"])
check("removal or a key card, gold for one: the key card", names(plan(Shop([FNP], removal_price=75), run(100)).buys),
      ["Feel No Pain"])
check("removal or an off-build card: the removal", names(plan(Shop([DEMON], removal_price=75), run(100)).buys), [REMOVAL])
check("gold for both: both, the key card first", names(plan(Shop([FNP], removal_price=75), run(150)).buys),
      ["Feel No Pain", REMOVAL])
check("a full belt: no potion", plan(Shop(potions=[FIRE, BLOCK]), run(500, potions_held=3)).buys, [])
check("the last free slot stays free", plan(Shop(potions=[FIRE, BLOCK]), run(500, potions_held=2)).buys, [])
check("one slot to spare: one potion", len(plan(Shop(potions=[FIRE, BLOCK]), run(500, potions_held=1)).buys), 1)
check("two slots (A4), one potion held: none", plan(Shop(potions=[FIRE]), run(500, potions_held=1, potion_slots=2)).buys, [])
check("Sozu: no potion", plan(Shop(potions=[FIRE]), run(500, relics=["Sozu"])).buys, [])
check("a potion the bot cannot judge is not bought", plan(Shop(potions=[ODD]), run(500)).buys, [])
check("the relic that fits the build", names(plan(Shop(relics=[RELIC, ASHES]), run(150)).buys), ["Made-up Ashes"])
check("the relic the LLM prefers", names(plan(Shop(relics=[RELIC, RELIC.__class__("Other", "Gain 1 gold.", 150)]),
                                             run(150), "Other").buys), ["Other"])
check("an owned relic is not bought again", plan(Shop(relics=[RELIC]), run(500, relics=["Made-up Anchor"])).buys, [])

# ---------- which card is removed
curse = DeckCard("Made-up Curse", "Curse", "Unplayable.", None)
d = exhaust_deck()
check("Strike before Defend", removal_target(run(0, d))[0].name, "Strike")
d.cards.append(curse)
check("curses first", removal_target(run(0, d))[0].name, "Made-up Curse")
check("Ascender's Bane is Eternal: the Strike goes", removal_target(run(0, exhaust_deck(ascension=5)))[0].name, "Strike")
d.cards = [c for c in d.cards if c.name not in ("Strike", "Made-up Curse")]
check("then Defend", removal_target(run(0, d))[0].name, "Defend")
sr = run(0, Deck.starter(), build="Strike", committed_at=6)
check("a Strike build keeps its Strikes", removal_target(sr)[0].name, "Defend")
from stsbot import context as cx
if "Whirlwind" in cx.build_names():  # a build only the user's guides know
    pyre = ShopCard("Pyre", 2, "Power", "Gain 1 Energy at the start of each turn.", 75)
    ww = run(200, Deck.starter(), build="Whirlwind", committed_at=6)
    check("a key card of a build only the guides know", names(plan(Shop([pyre]), ww).buys), ["Pyre"])
    check("an off-build card there", plan(Shop([ShopCard("Barricade", 3, "Power", "Block is not removed.", 75)]), ww).buys, [])
bane = Deck([DeckCard("Ascender's Bane", "Curse", "Unplayable. Ethereal.", None)])
check("nothing removable: no removal", plan(Shop(removal_price=75), run(500, bane)).buys, [])

# ---------- the LLM layer
answers, asked = [], []


def fake_ask(system, user, model=None, kind="", careful=False):
    asked.append(user)
    llm.last.update(seconds=0.0, error="", raw="")
    return answers.pop(0) if answers else None


def decide(shop, r, *replies):
    answers[:], asked[:] = replies, []
    return brain.decide_shop(shop, r)


real_ask, llm.ask = llm.ask, fake_ask
small = Shop([FNP, DEMON], [RELIC], [FIRE], 75)
ch = decide(small, run(200), {"buy": ["Card removal", "Feel no pain"], "reason": "thin"})
check("the LLM's list in its order", (names(ch.buys), ch.source), ([REMOVAL, "Feel No Pain"], "llm"))
check("the removal names its card", ch.buys[0].target, "Strike")
ch = decide(small, run(200), {"buy": []})
check("the LLM may buy nothing", (ch.buys, ch.source), ([], "llm"))
ch = decide(small, run(100), {"buy": ["Feel No Pain", "Card removal"]}, {"buy": ["Card removal"]})
check("over budget is asked again", (names(ch.buys), len(asked)), ([REMOVAL], 2))
check("and told why", "only 25 gold is left" in asked[1], True)
ch = decide(small, run(100), *[{"buy": ["Feel No Pain", "Card removal"]}] * 2)
check("over budget twice: what fits is bought", (names(ch.buys), ch.source), (["Feel No Pain"], "llm"))
ch = decide(small, run(100), *[{"buy": ["Whirlwind"]}] * 2)
check("not for sale, twice: the rules", (names(ch.buys), ch.source), (["Feel No Pain"], "rules"))
short = Shop([FNP], [RELIC.__class__("Anchor", "Start each combat with 10 Block.", 166)],
             [FIRE.__class__("Potion of Binding", FIRE.text, 50)], 75)
got = [names(brain._match_buys([n], short, run(334))[0]) for n in ("Relic Anchor", "Potion of Binding", "Potion Potion of Binding", "Relic Red Mask")]
check("names as the list writes them (run 11: Relic Anchor was refused)", got, [["Anchor"], ["Potion of Binding"], ["Potion of Binding"], []])
ch = decide(small, run(100), {"buy": "Feel No Pain"})
check("an answer that is not a list: the rules", ch.source, "rules")
ch = decide(small, run(100), None)
check("no answer: the rules", (names(ch.buys), ch.source), (["Feel No Pain"], "rules"))
ch = decide(small, run(500, potions_held=2), *[{"buy": ["Fire Potion"]}] * 2)
check("the LLM cannot fill the last potion slot", "Fire Potion" in names(ch.buys), False)
ch = decide(small, run(20))
check("nothing affordable: the LLM is not asked", (ch.buys, len(asked)), ([], 0))
two = Shop(relics=[RELIC, ASHES])
ch = decide(two, run(150), {"pick": "Made-up Anchor"}, None)
check("two relics: decide_relic's pick goes into the rules", names(ch.buys), ["Made-up Anchor"])
check("the relic question says shop, not chest", "Relics in the shop:" in asked[0], True)
check("and its pick is in the shop question", "Made-up Anchor fits this deck best" in asked[1], True)


def dead_ask(system, user, model=None, kind=""):
    asked.append(user)
    llm.last.update(seconds=20.0, error="no answer: timed out", raw="")


llm.ask, asked[:] = dead_ask, []
ch = brain.decide_shop(two, run(150))
check("Ollama down: the rules, after one wait", (names(ch.buys), ch.source, len(asked)), (["Made-up Ashes"], "rules", 1))
r = run(500)
brain.decide_shop(full, r)
check("deciding changes neither the gold nor the deck", (r.gold, len(r.deck.cards)), (500, 13))
llm.ask = real_ask

print(f"test_shop: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
