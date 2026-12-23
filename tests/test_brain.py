"""The LLM layer with a stand-in model: answers are checked, bad ones retried or replaced (run: python -m tests.test_brain).
With --live it also asks the real local model a few questions."""

import sys
import types

from stsbot import brain, ideas, llm
from stsbot.cards import effects_for
from stsbot.draft import Deck, DeckCard
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy, Offer

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def card(n, cost, text, kind):
    c = Card(n, cost, 0.4, 0.82)
    c.effects = effects_for(n, text, kind)
    return c


def fight():
    hand = [card("Strike", 1, "Deal 6 damage.", "Attack"), card("Defend", 1, "Gain 5 Block.", "Skill"),
            card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")]
    c = Combat(40, 80, 0, 1, 3, 2, hand, [Enemy(30, 40, 0.65, 0.7, 13, 1), Enemy(10, 20, 0.85, 0.7, 4, 1)])
    opts = []
    best = plan_turn(c, opts)
    return c, opts, best


answers = []


def cx_overview():
    from stsbot import context as _cx
    return _cx.overview_text()


def fake_ask(system, user, model=None, kind="", careful=False):
    llm.last.update(seconds=0.0, error="", raw="")
    return answers.pop(0) if answers else None


real_ask = llm.ask
llm.ask = fake_ask

c, opts, best = fight()
answers[:] = [{"plan": [{"card": "Defend", "target": 0}], "reason": "block"}]
ch = brain.decide_fight(c, opts, ["Shrinker Beetle", ""], [], best)
check("legal LLM play is used", (ch.source, c.hand[ch.action.card].name), ("llm", "Defend"))

answers[:] = [{"plan": [{"card": "Bash", "target": 1}]}, {"plan": [{"card": "Strike", "target": 2}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("too expensive (Bash at 1 energy) is retried", (ch.source, c.hand[ch.action.card].name, ch.action.target),
      ("llm", "Strike", 1))

answers[:] = [{"plan": [{"card": "Whirlwind"}]}, {"plan": [{"card": "Inflame"}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("two illegal answers: the simulator plays", ch.source, "simulator")

answers[:] = [{"plan": [{"card": "Strike", "target": 9}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("a bad target becomes the weakest living enemy", ch.action.target, 1)

answers[:] = [{"plan": [], "reason": "nothing useful"}, {"plan": [{"card": "Strike", "target": 1}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("ending the turn with energy and a playable card is asked again", c.hand[ch.action.card].name, "Strike")
answers[:] = [{"plan": [], "reason": "nothing useful"}, {"plan": [], "reason": "really"}]
check("a second 'end turn' stands (the LLM has the final say)", brain.decide_fight(c, opts, [], [], best).action, None)

answers[:] = [None]
check("no answer (Ollama down): the simulator plays", brain.decide_fight(c, opts, [], [], best).source, "simulator")

deck = Deck.starter()
offers = [Offer("Burning Pact", 1, "Skill", "", 0.3, 0.4), Offer("Body Slam", 1, "Attack", "", 0.5, 0.4)]
answers[:] = [{"pick": "Burning Pact", "build": "Exhaust / infinite", "reason": "core"}]
p = brain.decide_pick(offers, deck, 5, "flexible", None, True, 60, 80, 1)
EX = brain.canonical_build("Exhaust / infinite", "?")  # the Exhaust build's name in context/builds
check("pick and build from the LLM", (p.pick, p.build), (0, EX))

answers[:] = [{"pick": "skip", "build": "flexible"}]
p = brain.decide_pick(offers, deck, 2, "flexible", None, False, 60, 80, 1)
check("skip refused when the screen has no Skip: rules pick", (p.pick, p.source), (1, "rules"))

from stsbot.draft import DeckCard as _DC0
ex_deck = Deck.starter()
ex_deck.cards.append(_DC0("Burning Pact", "Skill", "Exhaust 1 card. Draw 2 cards.", 1))  # an Exhaust piece
answers[:] = [{"pick": "Body Slam", "build": "Barricade"}]
p = brain.decide_pick(offers, ex_deck, 9, "Exhaust / infinite", 6, True, 60, 80, None)
check("a committed build does not change", p.build, EX)

check("prompt has the deck summary", "deal damage" in brain.pick_prompt(offers, deck, 3, "flexible", None, True, 60, 80), True)
check("fight prompt has the incoming damage", "Incoming damage this enemy turn: 17" in brain.fight_prompt(c, opts, [], []),
      True)

answers[:] = [{"plan": [{"card": "Defend"}, {"card": "Strike", "target": 2}], "reason": "block then hit"}]
ch = brain.decide_fight(c, opts, [], [], best)
check("the rest of the LLM plan is kept", ch.rest, [("Strike", 1)])
a = brain.next_queued(c, ch.rest[0])
check("a queued play still legal is used", (c.hand[a.card].name, a.target), ("Strike", 1))
check("a queued card no longer in hand asks again", brain.next_queued(c, ("Inflame", None)), None)
check("new cards are named in the prompt", "Just drawn" in brain.fight_prompt(c, opts, [], [], ["Pommel Strike"]), True)

calm = Combat(40, 80, 0, 1, 3, 3, [card("Strike", 1, "Deal 6 damage.", "Attack"), card("Defend", 1, "Gain 5 Block.", "Skill")],
              [Enemy(30, 40, 0.65, 0.7, 0, 1)])
answers[:] = [{"plan": [{"card": "Defend"}]}, {"plan": [{"card": "Strike", "target": 1}]}]
ch = brain.decide_fight(calm, [], [], [], plan_turn(calm))
check("block with nothing attacking is asked again", calm.hand[ch.action.card].name, "Strike")
answers[:] = [{"plan": [{"card": "Defend"}]}, {"plan": [{"card": "Defend"}]}]
ch = brain.decide_fight(calm, [], [], [], plan_turn(calm))
check("the second answer stands (LLM has the final say)", calm.hand[ch.action.card].name, "Defend")

relics = [("Strawberry", "Raise your Max HP by 7."), ("Charon's Ashes", "Whenever you Exhaust a card, deal 3 damage.")]
answers[:] = [{"pick": "Charons Ashes", "build": "Exhaust / infinite", "reason": "exhaust"}]
rc = brain.decide_relic(relics, deck, 3, "flexible", None, 60, 80)
check("relic pick by name (loosely) and the build it decides", (rc.pick, rc.build, rc.source), (1, EX, "llm"))
answers[:] = [{"pick": "Charon's Ashes", "build": "Exhaust / infinite"}]
st_deck = Deck.starter()
st_deck.cards.append(_DC0("Inflame", "Power", "Gain 2 Strength.", 1))  # a Strength piece
check("a committed build stays", brain.decide_relic(relics, st_deck, 9, "Strength", 6, 60, 80).build, "Strength")
answers[:] = [None]
check("no answer: the first relic", brain.decide_relic(relics, deck, 3, "flexible", None, 60, 80).pick, 0)
check("relic prompt lists the relics", "Strawberry" in brain.relic_prompt(relics, deck, 3, "flexible", None, 60, 80), True)

opts_ev = [("Share Knowledge", "Choose 1 of 5 random cards."), ("Rip the Leech Off", "Lose 5 HP. Gain a Colorless card reward.")]
answers[:] = [{"option": 2, "reason": "colorless"}]
check("event option from the LLM", brain.decide_event("Brain Leech", "A sharp pain", opts_ev, deck, 3, "flexible", 58, 80, 109, 0).option, 1)
answers[:] = [{"option": 7}]
check("an option out of range falls back to the rules' pick", brain.decide_event("X", "", opts_ev, deck, 3, "flexible", 58, 80, 109, 0).source, "rules")
check("event prompt has the story and options", "A sharp pain" in brain.event_prompt("Brain Leech", "A sharp pain", opts_ev, deck, 3, "flexible", 58, 80, 109) and "2. Rip" in brain.event_prompt("Brain Leech", "A sharp pain", opts_ev, deck, 3, "flexible", 58, 80, 109), True)

from stsbot.draft import Deck as _Deck, DeckCard as _DC
strike_deck = _Deck.starter()
strike_deck.cards.append(_DC("Pommel Strike", "Attack", "Deal 9 damage. Draw 1 card.", 1))
offs = [Offer("Breakthrough", 1, "Attack", "Lose 1 HP. Deal 9 damage to ALL enemies.", 0.3, 0.4),
        Offer("Hellraiser", 2, "Power", "Whenever you draw a card containing Strike, it is played.", 0.5, 0.4)]
answers[:] = [{"pick": "Hellraiser", "build": "Self-damage"}]
check("no switch to a build with no piece in the deck", brain.decide_pick(offs, strike_deck, 7, "Exhaust / infinite", 6, True, 60, 80, 1).build, "flexible")
answers[:] = [{"pick": "Hellraiser", "build": "Strike"}]
check("a commitment with no pieces can change to a build the deck has", brain.decide_pick(offs, strike_deck, 7, "Exhaust / infinite", 6, True, 60, 80, 1).build,
      brain.canonical_build("Strike", "?"))
from stsbot.draft import Deck as _D2
check("until a build is committed the prompt uses the overview",
      "Builds to choose from" in brain.guide_for("flexible", None, _D2.starter()) or not cx_overview(), True)
check("once committed only that build's file", brain.guide_for("Strike", 7, strike_deck).startswith("# Strike") or not cx_overview(), True)
check("Strike counts the starter Strikes", brain.build_pieces("Strike", strike_deck) >= 2, True)

veg = [("Trudge On", "Gain 78 Gold. Lose 8 HP."), ("Rest", "Heal 24 HP. Fight some enemies.")]
answers[:] = [{"option": 2, "reason": "rest when HP is low"}, {"option": 1, "reason": "gold"}]
check("healing at full HP is asked again", brain.decide_event("Dense Vegetation", "", veg, deck, 3, "flexible", 80, 80, 119, 0).option, 0)
answers[:] = [{"option": 2}]
check("healing when HP is low is fine", brain.decide_event("Dense Vegetation", "", veg, deck, 3, "flexible", 20, 80, 119, 0).option, 1)
check("the prompt says HP is full", "HP is FULL" in brain.event_prompt("X", "", veg, deck, 3, "flexible", 80, 80, 1), True)

from stsbot import context as cx
from types import SimpleNamespace as NS

wall = NS(cards=[NS(name=n, kind="Skill", text="Gain 8 Block.") for n in ("Shrug It Off", "Taunt", "Iron Wave", "Defend")])
barricade, slam = [NS(name="Barricade")], [NS(name="Body Slam")]
check("Barricade with block cards in the deck", "take it unless" in brain.block_build_note(barricade, wall, "flexible", None), True)
check("not when another build is chosen", brain.block_build_note(barricade, wall, "Strength", 6), "")
check("Body Slam alone: no word", brain.block_build_note(slam, wall, "flexible", None), "")
wall.cards.append(NS(name="Barricade", kind="Power", text=""))
check("Body Slam once Barricade is in the deck", "key card" in brain.block_build_note(slam, wall, "Barricade", 9), True)
check("OCR '+' read as i is put right", cx.proper_name("Body Slami"), "Body Slam+")
check("a clipped name is completed", cx.proper_name("Forgotten Ritu"), "Forgotten Ritual")
check("a plain name stays", cx.proper_name("Strike"), "Strike")
c.hand[0].name = "Quux of Zanzibar"
c.hand[0].effects.text = "Gain 3 Strength."
check("a card not in the list shows its screen text", "text read on screen" in brain.fight_prompt(c, opts, [], []), True)

# ---------- what taking a card did for real players, in place of the tiers (off unless STSBOT_ON=winrates)
from stsbot import builds
from tools import pickreplay
real_rates, real_tier, was_off = cx._pick_rates, cx.tier, "winrates" in ideas.off
cx._pick_rates = lambda: {"Inflame": [22.1, 1029, 27.4, 2018], "Demon Form": [33.3, 703, 32.9, 916]}
cx.tier = lambda name: "S"
two = [types.SimpleNamespace(name=n) for n in ("Inflame", "Demon Form", "Strike")]
ideas.off.add("winrates")
off = brain.pick_prompt(two, deck, 7, "Strength", 6, True, 60, 80)
tier_worth = builds.tier_value("Inflame")
ideas.off.discard("winrates")
on = brain.pick_prompt(two, deck, 7, "Strength", 6, True, 60, 80)
rate_worth = builds.tier_value("Inflame"), builds.tier_value("Demon Form")
cards = lambda p: [l for l in p.split("Offered cards:")[-1].split("\n") if l.startswith("- ")]
if cx.available():
    check("tiers without the switch", (all("tier S" in l for l in cards(off)), "real runs" in off), (True, False))
    check("real numbers with it", (any("tier" in l for l in cards(on)), [l[l.index("["):] for l in cards(on) if "[" in l]),
          (False, ["[real runs: 22% won when it was taken, 27% when skipped: -5]", "[real runs: 33% won when it was taken, 33% when skipped: +0]"]))
    check("the rules' value follows", (tier_worth, rate_worth[0] < rate_worth[1] < 6), (8.0, True))
    check("the replay asks exactly the bot's question", pickreplay.with_rates(off), on)
    ideas.off.discard("winrates")
    cx._pick_rates = dict
    check("without the numbers the tiers stay", all("tier S" in l for l in cards(brain.pick_prompt(two, deck, 7, "Strength", 6, True, 60, 80))), True)
check("its rules name no tiers", "tier" in brain.PICK_SYSTEM_RATES, False)
check("the replay knows the offer", pickreplay.offered(off), ["Inflame", "Demon Form", "Strike"])
done = {"offers": ["Inflame", "Demon Form"], "build": "Strength", "plain": "Inflame", "again": "Inflame", "rates": "Demon Form"}
check("a changed pick is counted", "1 differ from the first answer, 1 from both" in pickreplay.summary([done]), True)
cx._pick_rates, cx.tier = real_rates, real_tier
(ideas.off.add if was_off else ideas.off.discard)("winrates")

llm.ask = real_ask
if "--live" in sys.argv:
    c, opts, best = fight()
    ch = brain.decide_fight(c, opts, ["Shrinker Beetle", ""], ["Burning Blood"], best)
    print("live fight:", ch.source, None if ch.action is None else c.hand[ch.action.card].name, "|", ch.reason,
          f"| {llm.last['seconds']:.1f}s")
    check("live fight answer is legal", ch.source, "llm")
    p = brain.decide_pick(offers, deck, 7, "flexible", None, True, 60, 80, None)
    print("live pick:", p.source, None if p.pick is None else offers[p.pick].name, p.build, "|", p.reason)
    check("live pick commits by floor 7", p.build != "flexible", True)

print(f"test_brain: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
