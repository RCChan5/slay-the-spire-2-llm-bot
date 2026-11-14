"""Benchmark local models on the bot's own decisions (python -m tools.llmbench MODEL [MODEL ...]).

The same prompts go to each model several times: a card pick (Hellraiser vs others, Strike deck), fight turns
(Slippery boss with Whirlwind, Infection in hand, a kill that stops an attack) and an event. Prints the answers,
how often each model gave the same answer, and the time per answer (the first call, which loads the model,
is left out).
"""

import collections
import sys
import time

from stsbot import brain, llm
from stsbot.cards import effects_for
from stsbot.draft import Deck, DeckCard
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy, Offer

REPEATS = 3


def card(n, cost, text, kind, x=False):
    c = Card(n, cost, 0.4, 0.82)
    c.effects = effects_for(n, text, kind)
    c.x_cost = x
    return c


def strike_deck():
    d = Deck.starter()
    for n, k, t, c in (("Pommel Strike", "Attack", "Deal 9 damage. Draw 1 card.", 1), ("Rampage", "Attack", "Deal 8 damage.", 1),
                       ("Taunt", "Skill", "Gain 7 Block. Apply 1 Vulnerable.", 1), ("Dredge", "Skill", "", 1)):
        d.cards.append(DeckCard(n, k, t, c))
    return d


def cases():
    out = []
    offers = [Offer("Molten Fist", 1, "Attack", "Deal 10 damage. Double the enemy's Vulnerable. Exhaust.", 0.3, 0.4),
              Offer("Breakthrough", 1, "Attack", "Lose 1 HP. Deal 9 damage to ALL enemies.", 0.5, 0.4),
              Offer("Hellraiser", 2, "Power", "Whenever you draw a card containing Strike, it is played against a random enemy.", 0.7, 0.4)]
    out.append(("pick: Hellraiser deck", "Hellraiser",
                lambda: (lambda p: None if p.pick is None else offers[p.pick].name)(
                    brain.decide_pick(offers, strike_deck(), 7, "Exhaust / infinite", 6, True, 60, 80, 1))))
    # Slippery boss: Whirlwind first strips stacks
    def slippery():
        hand = [card("Whirlwind", None, "Deal 5 damage to ALL enemies X times.", "Attack", True),
                card("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack"), card("Strike", 1, "Deal 6 damage.", "Attack"),
                card("Defend", 1, "Gain 5 Block.", "Skill")]
        e = Enemy(173, 173, 0.7, 0.7, 0, 1)
        e.statuses["Slippery"] = 8
        c = Combat(53, 98, 0, 3, 3, 1, hand, [e])
        o = []
        best = plan_turn(c, o)
        ch = brain.decide_fight(c, o, ["Vantom"], [], best)
        return "end" if ch.action is None else c.hand[ch.action.card].name
    out.append(("fight: Slippery 8", "Whirlwind", slippery))

    def infection():
        hand = [card("Defend", 1, "Gain 5 Block.", "Skill"),
                card("Infection", None, "At the end of your turn, if this is in your Hand, take 3 damage.", "Status")]
        c = Combat(35, 80, 0, 1, 3, 7, hand, [Enemy(12, 20, 0.7, 0.7, 0, 1)])
        o = []
        best = plan_turn(c, o)
        ch = brain.decide_fight(c, o, [""], [], best)
        return "end" if ch.action is None else c.hand[ch.action.card].name
    out.append(("fight: Infection, nothing attacking", "Defend", infection))

    def kill():
        hand = [card("Strike", 1, "Deal 6 damage.", "Attack"), card("Defend", 1, "Gain 5 Block.", "Skill"),
                card("Defend", 1, "Gain 5 Block.", "Skill")]
        c = Combat(30, 80, 0, 1, 3, 4, hand, [Enemy(5, 55, 0.7, 0.7, 11, 1)])
        o = []
        best = plan_turn(c, o)
        ch = brain.decide_fight(c, o, ["Wurm Crawler"], [], best)
        return "end" if ch.action is None else c.hand[ch.action.card].name
    out.append(("fight: kill stops an 11 hit", "Strike", kill))

    opts = [("Share Knowledge", "Choose 1 of 5 random cards to add to your Deck."),
            ("Rip the Leech Off", "Lose 5 HP. Gain a Colorless card reward.")]
    out.append(("event: Brain Leech at 20/80 HP", "Share Knowledge",
                lambda: opts[brain.decide_event("Brain Leech", "A sharp pain is felt atop your head.", opts, strike_deck(),
                                                5, "flexible", 20, 80, 99, 0).option][0]))
    return out


def run(model):
    real = llm.ask
    llm.ask = lambda *a, **k: real(*a, **{**k, "model": model})
    real(  "Answer in JSON.", 'Reply with {"ok": true}.', model=model)  # load it
    results = {}
    try:
        for name, want, fn in cases():
            answers, secs = [], []
            for _ in range(REPEATS):
                t = time.time()
                answers.append(fn())
                secs.append(time.time() - t)
            results[name] = (want, answers, sum(secs) / len(secs))
    finally:
        llm.ask = real
    return results


def main():
    models = sys.argv[1:] or [llm.MODEL]
    table = {m: run(m) for m in models}
    for m, res in table.items():
        print(f"\n=== {m}")
        good = total = 0
        times = []
        for name, (want, answers, sec) in res.items():
            top, n = collections.Counter(answers).most_common(1)[0]
            good += sum(a == want for a in answers)
            total += len(answers)
            times.append(sec)
            print(f"  {name:38s} want {want:16s} got {answers}  ({n}/{len(answers)} same, {sec:.1f}s each)")
        print(f"  -> right {good}/{total}, average {sum(times) / len(times):.1f}s per decision")


if __name__ == "__main__":
    main()
