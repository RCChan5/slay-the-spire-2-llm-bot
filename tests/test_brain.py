"""The LLM layer with a stand-in model: answers are checked, bad ones retried or replaced (run: python -m tests.test_brain).
With --live it also asks the real local model a few questions."""

import sys
import types

from stsbot import brain, ideas, llm
from stsbot.cards import effects_for
from stsbot.draft import Deck, DeckCard
from stsbot.planner import Action, Plan, plan_turn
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


def fake_ask(system, user, model=None, kind="", careful=False, quick=False):
    llm.last.update(seconds=0.0, error="", raw="")
    return answers.pop(0) if answers else None


real_ask = llm.ask
llm.ask = fake_ask
ideas.off |= {"quickeasy", "quick"}  # the questions here are thought about; without: further down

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
answers[:] = [{"plan": [{"card": "Strike", "target": 1}, {"card": "Defend"}]}, {"plan": [{"card": "Defend"}]}]
ch = brain.decide_fight(c, opts, [], [], best)  # 1 energy
check("a plan that costs more than the energy is asked again", (c.hand[ch.action.card].name, "= 2 energy (Strike, Defend), but you have 1" in
      brain._too_dear(c, [{"card": "Strike"}, {"card": "Defend"}], best), ch.tries[0]["refused"][:23]), ("Defend", True, "Your plan costs 1 + 1 ="))
c.hand.append(card("Bloodletting", 0, "Lose 3 HP. Gain 2 Energy.", "Skill"))
check("not with a card that gives energy", brain._too_dear(c, [{"card": "Bloodletting"}, {"card": "Strike"}, {"card": "Defend"}], best), "")
c.hand.pop()

answers[:] = [{"plan": [{"card": "Strike", "target": 9}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("a bad target becomes the weakest living enemy", ch.action.target, 1)

answers[:] = [{"plan": [], "reason": "nothing useful"}, {"plan": [{"card": "Strike", "target": 1}]}]
ch = brain.decide_fight(c, opts, [], [], best)
check("ending the turn with energy and a playable card is asked again", c.hand[ch.action.card].name, "Strike")
answers[:] = [{"plan": [], "reason": "nothing useful"}, {"plan": [], "reason": "really"}]
check("a second 'end turn' stands (the LLM has the final say)", brain.decide_fight(c, opts, [], [], best).action, None)

answers[:] = [None]
ch = brain.decide_fight(c, opts, [], [], best)
check("no answer (Ollama down): the simulator plays", ch.source, "simulator")
two = Plan([Action(i, 1 if h.effects.needs_target else None) for i, h in enumerate(c.hand)][:2])
answers[:] = [None]
ch = brain.decide_fight(c, opts, [], [], two)
check("and its whole plan is kept, so the next card is not asked about again", (ch.action, ch.rest),
      (two.actions[0], [(c.hand[1].name, two.actions[1].target)]))

# without thinking (switches "quick" and "quickeasy")
asked, before = [], ideas.off
llm.ask = lambda system, user, kind="", careful=False, quick=False: asked.append(quick) or fake_ask(system, user)
hurt = lambda n: Plan([Action(0, None)], why=f"take {n} of 30")
strike = {"plan": [{"card": "Strike", "target": 1}]}
for name, room, loss, want in ((None, "normal", 0, False), ("quick", "boss", 0, True), ("quickeasy", "normal", 0, True), ("quickeasy", "boss", 0, False), ("quickeasy", "elite", 0, False),
                               ("quickeasy", "normal", c.hp - 10, False)):
    ideas.off = before - {name}
    answers[:] = [strike]
    brain.decide_fight(c, opts, [], [], hurt(loss), room=room)
    check(f"without thinking: {name}, {room} fight, {loss} HP lost", asked.pop(), want)
ideas.off = before - {"quick"}
answers[:] = [{"plan": [{"card": "Whirlwind"}]}, strike]
brain.decide_fight(c, opts, [], [], best)
check("asked again after an illegal play: with thinking", asked, [True, False])
answers[:] = [strike]
check("and both questions are for the log", [(t["quick"], bool(t["refused"])) for t in brain.decide_fight(c, opts, [], [], best).tries], [(True, False)])
ideas.off, asked[:] = before, []
slow = [0.0]


def slow_ask(system, user, kind="", careful=False, quick=False):
    asked.append(quick)
    llm.last.update(seconds=slow[0], error="" if answers[0] else "no answer: took too long")
    return answers.pop(0)


llm.ask = slow_ask
for secs, want in ((10.0, [False, False]), (34.0, [False, True])):
    slow[0], asked[:], answers[:] = secs, [], [{"plan": [{"card": "Whirlwind"}]}, strike]
    ch = brain.decide_fight(c, opts, [], [], best)
    check(f"refused after {secs:.0f} s: thought about again only if it was quick", (asked, [bool(t["refused"]) for t in ch.tries], ch.ran_out),
          (want, [True, False], False))
asked[:], answers[:] = [], [None]
check("out of time", (brain.decide_fight(c, opts, [], [], best).ran_out, asked), (True, [False]))
asked[:], answers[:] = [], [{"plan": [{"card": "Whirlwind"}]}, strike]
brain.decide_fight(c, opts, [], [], best, tired=True)
check("later in that turn nothing is thought about", asked, [True, True])
llm.last.update(seconds=0.0, error="")
llm.ask = fake_ask

# where the simulator is sure, Qwen4 need not be asked (switch "trust")
sure = Plan([Action(0, 1)], lead=4.0, tries=24)
check("a clear lead", brain.simulator_sure(c, [sure]), all(h.effects.known for h in c.hand))
check("not with a small lead, few tries, potions, or nothing compared", [
    brain.simulator_sure(c, [p], pots) for p, pots in ((Plan([Action(0, 1)], lead=2.0, tries=24), ()), (Plan([Action(0, 1)], lead=4.0, tries=2), ()),
                                                       (sure, ("x",)), (Plan([Action(0, 1)]), ()))], [False] * 4)
check("off until it is asked for", ideas.on("trust"), False)
n0, n1 = c.hand[0].name, c.hand[1].name
t0, t1 = (1 if h.effects.needs_target else None for h in c.hand[:2])
first, other = Plan([Action(0, t0), Action(1, t1)], lead=4.0, tries=24, behind=0.0), Plan([Action(1, t1)], behind=4.0, tries=24)
got = brain.compared(c, [first, other], brain.FightChoice(Action(1, t1), "", "llm", [(n0, t0)]))
check("the log: the same cards in another order", (got["same"], got["behind"], got["lead"]), (True, 0.0, 4.0))
got = brain.compared(c, [first, other], brain.FightChoice(Action(1, t1), "", "llm"))
check("the log: another plan of the simulator", (got["same"], got["behind"]), (False, 4.0))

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
c.energy = 2
ch = brain.decide_fight(c, opts, [], [], best)
c.energy = 1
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
from stsbot.events import Option, best_option, gives_up, spaced
bridge = [("Overcome", "Inflame+ is removed from your Deck."), ("Hold On", "Lose 3 HP. A different card is chosen.")]
have = _Deck.starter()
have.cards.append(_DC("Inflame+", "Power", "Gain 3 Strength.", 1))
answers[:] = [{"option": 1, "reason": "free removal"}, {"option": 2, "reason": "keep Inflame"}]
check("a good card taken away is asked about again (Slippery Bridge, 2026-12-29)",
      brain.decide_event("Slippery Bridge", "", bridge, have, 40, "Strike", 60, 80, 119, 0).option, 1)
check("lost spaces are put back", [spaced(t) for t in ("ReceiveGreed. Gain 333 Gold.", "Add 1Guilty", "drops2Relics", "Add 1 random Curseto your Deck",
      "At the start of your 2nd turn, gain 18 Block.")], ["Receive Greed. Gain 333 Gold.", "Add 1 Guilty", "drops 2 Relics",
      "Add 1 random Curse to your Deck", "At the start of your 2nd turn, gain 18 Block."])
pearl = [Option("Cursed Pearl", "Receive Greed. Gain 333 Gold.", 0, 0), Option("Precise Scissors", "Gain 40 Gold.", 0, 0)]
check("a curse for gold, until a learned rule says never", [best_option(pearl, 80, 80, rules=r)[0] for r in (
    [], ["Never take Greed or accept Clumsy for gold or a relic."], ["Never take Clumsy."])], [0, 1, 0])
check("a curse that is not read makes it free gold", best_option([Option("Cursed Pearl", "Receive . Gain 333 Gold.", 0, 0)], 80, 80)[1][0][0], 7.4)
check("and costs something by the rules too", best_option([Option(t, x, 0, 0) for t, x in bridge], 60, 80, [d.name for d in have.cards])[0], 1)
check("which cards an option takes", [gives_up(x, ["Strike", "Bash", "Inflame+"]) for x in (
    "Strike is removed from your Deck.", "Lose Bash. Obtain a Relic.", "Upgrade Bash.", "Lose 3 HP. Upgrade Inflame+.")], [[], ["Bash"], [], []])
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

# ---------- the user's choice (2026-12-23): commit when a build's pieces are there, not by a floor
late = brain.pick_prompt(offers, deck, 12, "flexible", None, True, 60, 80).split("Offered cards:")[-1]
check("no floor forces a build", "commit to a build now" in late, False)
check("the card and relic questions name the commit line",
      all('"Commit when" line' in s for s in (brain.PICK_SYSTEM, brain.RELIC_SYSTEM)), True)
from stsbot import review
check("nor do the run's review and its rules bring the floor back",
      ["commit to a build\nearly" in s or "pick a build early" in s for s in (review.REVIEW_SYSTEM, review.RULES_SYSTEM)],
      [False, False])

# ---------- real players' win rates in the card question (off unless STSBOT_ON=winrates)
from tools import pickreplay
real_rate = cx.win_rate
cx.win_rate = lambda name: {"Inflame": (22.1, 25.6), "Demon Form": (29.4, 25.6)}.get(name)
two = [types.SimpleNamespace(name=n) for n in ("Inflame", "Demon Form", "Strike")]
off = brain.pick_prompt(two, deck, 7, "Strength", 6, True, 60, 80)
check("no win rates by default", "real runs" in off, False)
ideas.off.discard("winrates")
on = brain.pick_prompt(two, deck, 7, "Strength", 6, True, 60, 80)
ideas.off.add("winrates")
check("with the switch", ("Demon Form" in on, on.count("[real runs with it: ")), (True, 2))
check("the replay asks exactly the bot's question", pickreplay.with_rates(off), on)
check("and knows the offer", pickreplay.offered(off), ["Inflame", "Demon Form", "Strike"])
done = {"offers": ["Inflame", "Demon Form"], "build": "Strength", "plain": "Inflame", "again": "Inflame", "rates": "Demon Form"}
check("a changed pick is counted", "1 differ from the first answer, 1 from both" in pickreplay.summary([done]), True)
cx.win_rate = real_rate

llm.ask = real_ask
if "--live" in sys.argv:
    c, opts, best = fight()
    ch = brain.decide_fight(c, opts, ["Shrinker Beetle", ""], ["Burning Blood"], best)
    print("live fight:", ch.source, None if ch.action is None else c.hand[ch.action.card].name, "|", ch.reason,
          f"| {llm.last['seconds']:.1f}s")
    check("live fight answer is legal", ch.source, "llm")
    p = brain.decide_pick(offers, deck, 7, "flexible", None, True, 60, 80, None)
    print("live pick:", p.source, None if p.pick is None else offers[p.pick].name, p.build, "|", p.reason)

def sick(n, damage=0):
    infection = card("Infection", None, "Unplayable. At the end of your turn, if this is in your Hand, take 3 damage.", "Status")
    return Combat(20, 80, 0, 2, 3, 10, [card("Defend", 1, "Gain 5 Block.", "Skill"), card("Strike", 1, "Deal 6 damage.", "Attack")]
                  + [infection] * n, [Enemy(12, 19, 0.7, 0.7, damage)])


check("Infections in hand are damage that block stops (run 24)",
      [(c.coming, brain._wasted_block(c, c.hand[0].effects)) for c in (sick(0), sick(3), sick(3, 4))], [(0, True), (9, False), (13, False)])
told = [brain.fight_prompt(sick(n), [], ["Wriggler"], []) for n in (0, 3)]
check("and Qwen4 is told", [("Nothing is attacking" in t, "9 more at the end of this turn" in t) for t in told],
      [(True, False), (False, True)])

check("a boss's card reward says that the act is over, others do not",
      ["already beaten" in brain.pick_prompt(offers, deck, f, "flexible", None, True, 20, 80) for f in (16, 17, 33, 34)], [False, True, True, False])

print(f"test_brain: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
