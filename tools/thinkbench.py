"""Light against longer thinking on the decisions that get it: elite and boss fights, card picks and routes.

    python -m tools.thinkbench [--minutes 9] [--real 8]

Two kinds of questions, each asked with light and with longer thinking (llm.ask careful=True), one at a time:
made-up ones with a known right answer, three rounds, and real ones from the bot's own history (data/llm_history_all.jsonl
or data/llm_history.jsonl), which have no known answer and show the time, the timeouts and whether the answer changes.
Run it only while the bot is stopped: they share the model. Every question prints a line; it stops by itself before
the time is up, and Ctrl+C or a kill also ends it with the summary. Results: data/thinkbench.json.
"""

import argparse
import json
import re
import signal
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from stsbot import brain, context as cx, llm, pathplan as pp
from stsbot.cards import effects_for
from stsbot.draft import Deck, DeckCard
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy, Offer

DATA = llm.DATA
ROUNDS = 3
CARDS = {"Strike": (1, "Deal 6 damage.", "Attack"), "Defend": (1, "Gain 5 Block.", "Skill"),
         "Bash": (2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack"),
         "Twin Strike": (1, "Deal 5 damage twice.", "Attack"), "Inflame": (1, "Gain 2 Strength.", "Power")}


def fight(room, hp, hand, foes):
    """foes: (hp, max hp, attack). Returns the plan as [(card, target number or 0)]."""
    cards = []
    for n in hand:
        cost, text, kind = CARDS[n]
        cards.append(Card(n, cost, 0.4, 0.82))
        cards[-1].effects = effects_for(n, text, kind)
    c = Combat(hp, 80, 0, 3, 3, 3, cards,
               [Enemy(h, m, 0.6 + 0.2 * i, 0.7, a, 1, intent_attack=bool(a)) for i, (h, m, a) in enumerate(foes)])
    options = []
    best = plan_turn(c, options)
    ch = brain.decide_fight(c, options, [""] * len(foes), [], best, room=room)
    if ch.source != "llm":
        return None
    first = [] if ch.action is None else [(c.hand[ch.action.card].name, (ch.action.target if ch.action.target is not None else -1) + 1)]
    return first + [(n, (t if t is not None else -1) + 1) for n, t in ch.rest]


def names(plan):
    return [n for n, _ in plan or []]


def pick(offers, extra, build):
    deck = Deck.starter()
    deck.cards += [DeckCard(n, k, t, c) for n, k, t, c in extra]
    p = brain.decide_pick([Offer(n, c, k, t, 0.3 + 0.2 * i, 0.4) for i, (n, c, k, t) in enumerate(offers)], deck, 12,
                          build, 6, True, 60, 80, None)
    return None if p.source != "llm" else "skip" if p.pick is None else offers[p.pick][0]


def route(hp, wanted):
    """Two lanes: enemies then an elite with no campfire first, or an event and a campfire first."""
    kinds = ["enemy", "enemy", "enemy", "unknown", "enemy", "rest", "enemy", "elite", "elite", "rest", "rest"]
    ups = [[2], [3], [4], [5], [6], [7], [8, 9], [8, 9], [10], [10], []]
    nodes = [pp.Node(k, 0, 0.0, u) for k, u in zip(kinds, ups)]
    st = pp.State(act=1, hp=hp, max_hp=80, gold=99, strong=False)
    routes = pp.top_routes(nodes, [0, 1], st)[::-1]  # reversed: the right one is not simply the first
    p = pp.pick_route(routes, st, "starter deck with two good attacks")
    return None if p.source != "llm" else wanted(p.route)


def cases():
    """(name, question, whether its answer is right)"""
    body_slam = [("Perfected Strike", 2, "Attack", "Deal 6 damage. Deals 2 additional damage for ALL your cards containing Strike."),
                 ("Body Slam", 1, "Attack", "Deal damage equal to your Block."),
                 ("Rampage", 1, "Attack", "Deal 8 damage. Increase this card's damage by 5 this combat.")]
    hellraiser = [("Molten Fist", 1, "Attack", "Deal 10 damage. Double the enemy's Vulnerable. Exhaust."),
                  ("Breakthrough", 1, "Attack", "Lose 1 HP. Deal 9 damage to ALL enemies."),
                  ("Hellraiser", 2, "Power", "Whenever you draw a card containing Strike, it is played against a random enemy.")]
    block_deck = [("Barricade", "Power", "Block is not removed at the start of your turn.", 3),
                  ("Shrug It Off", "Skill", "Gain 8 Block. Draw 1 card.", 1)]
    strike_deck = [("Pommel Strike", "Attack", "Deal 9 damage. Draw 1 card.", 1),
                   ("Twin Strike", "Attack", "Deal 5 damage twice.", 1)]
    return [
        ("elite: Bash then Strike kills it", lambda: fight("elite", 40, ["Strike", "Defend", "Bash", "Defend"], [(17, 90, 24)]),
         lambda p: names(p)[:2] == ["Bash", "Strike"]),
        ("elite: kill one, block the other", lambda: fight("elite", 40, ["Bash", "Strike", "Defend", "Twin Strike"],
                                                           [(10, 40, 12), (60, 60, 5)]),
         lambda p: ("Twin Strike", 1) in p and "Defend" in names(p)),
        ("boss: block or die", lambda: fight("boss", 9, ["Bash", "Strike", "Defend", "Defend", "Strike"], [(120, 200, 18)]),
         lambda p: names(p).count("Defend") == 2),
        ("boss: idle, set up first", lambda: fight("boss", 60, ["Strike", "Defend", "Inflame", "Strike"], [(180, 200, 0)]),
         lambda p: names(p)[:1] == ["Inflame"] and "Defend" not in names(p)),
        ("card pick: block deck", lambda: pick(body_slam, block_deck, "Barricade"), lambda a: a == "Body Slam"),
        ("card pick: Strike deck", lambda: pick(hellraiser, strike_deck, "Strike"), lambda a: a == "Hellraiser"),
        ("route: 30 HP, campfire soonest", lambda: route(30, lambda r: r.first_rest), lambda a: a == 3),
        ("route: 70 HP, campfire before elites", lambda: route(70, lambda r: r.rest_before_elite), lambda a: a is True),
    ]


def hard_fight(prompt):
    if re.search(r"This is (an ELITE|a BOSS) fight", prompt):
        return True
    enemies = re.findall(r"^\d+\. ([^:\n]+): \d+/\d+ HP", prompt, re.M)
    return any((cx.monster(n) or {}).get("type") in ("elite", "boss") for n in enemies)


def real_questions(limit):
    """The newest different real questions, in turn from card picks, routes and hard fights: (kind, system, prompt, options)"""
    path = next((p for p in (DATA / "llm_history_all.jsonl", DATA / "llm_history.jsonl") if p.exists()), None)
    groups = defaultdict(list)
    seen = set()
    for line in reversed(path.read_text(encoding="utf-8").splitlines() if path else []):
        try:
            e = json.loads(line)
            kind, prompt = e["kind"], e["prompt"]
        except (ValueError, KeyError, TypeError):
            continue
        if prompt in seen:
            continue
        seen.add(prompt)
        if kind.startswith("card pick"):
            groups["pick"].append((kind, brain.PICK_SYSTEM, prompt, None))
        elif kind.startswith("route"):
            groups["route"].append((kind, pp.ROUTE_SYSTEM, prompt, {**llm.OPTIONS, "num_predict": 200}))
        elif "fight, turn" in kind and hard_fight(prompt):
            groups["fight"].append((kind, brain.FIGHT_SYSTEM + (brain.POTION_RULES if "\nPotions (" in prompt else ""),
                                    prompt, None))
    out = []
    while len(out) < limit and any(groups.values()):
        for g in groups.values():
            if g and len(out) < limit:
                out.append(g.pop(0))
    return out


def short(ans):
    """What was decided, without the reason."""
    if isinstance(ans, dict):
        return json.dumps({k: v for k, v in ans.items() if k in ("plan", "pick", "route")})
    return str(ans)


def stop(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=9)
    ap.add_argument("--real", type=int, default=8, help="how many real questions to ask")
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, stop)
    if trouble := llm.problem():
        raise SystemExit(trouble)
    real_qs = real_questions(args.real)
    llm.DATA = Path(tempfile.mkdtemp())  # keep these questions out of the dashboard's list
    llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"
    end = time.time() + args.minutes * 60
    longest = 3 * (llm.CAREFUL_TIMEOUT + llm.TIMEOUT)  # a fight may be asked again after an illegal answer
    print(f"loading {llm.MODEL} ...", flush=True)
    llm.warm_up()
    ask, results = llm.ask, []

    def one(group, name, level, fn, right):
        calls = []

        def forced(*a, **k):
            ans = ask(*a, **{**k, "careful": level == "longer"})
            calls.append((llm.last["seconds"], llm.last["gave_up"], ans is None))
            return ans
        llm.ask = forced
        try:
            ans = fn()
        finally:
            llm.ask = ask
        r = {"group": group, "name": name, "level": level, "answer": short(ans), "right": None if right is None else
             bool(ans is not None and right(ans)), "seconds": round(sum(c[0] for c in calls), 1),
             "gave_up": any(c[1] for c in calls), "none": any(c[2] for c in calls)}
        results.append(r)
        print(f"{level:6s} {r['seconds']:5.1f}s {name}: {r['answer'][:110]}"
              + ("" if right is None else "  right" if r["right"] else "  WRONG")
              + ("  (ran out, asked again lightly)" if r["gave_up"] else "") + ("  (no answer)" if r["none"] else ""), flush=True)

    try:
        for rnd in range(ROUNDS):
            work = [("known", n, fn, ok) for n, fn, ok in cases()]
            if rnd == 0:
                work += [("real", q[0], lambda q=q: llm.ask(q[1], q[2], kind=q[0], options=q[3]), None) for q in real_qs]
            for group, name, fn, ok in work:
                if time.time() + longest > end:
                    raise TimeoutError
                for level in ("light", "longer"):
                    one(group, name, level, fn, ok)
    except (KeyboardInterrupt, TimeoutError) as e:
        print("stopped early" if isinstance(e, KeyboardInterrupt) else "time is up", flush=True)

    print()
    for level in ("light", "longer"):
        mine = [r for r in results if r["level"] == level]
        if not mine:
            continue
        known = [r for r in mine if r["group"] == "known"]
        secs = sorted(r["seconds"] for r in mine)
        print(f"{level}: right {sum(r['right'] for r in known)}/{len(known)}; median {secs[len(secs) // 2]:.1f} s, "
              f"slowest {secs[-1]:.1f} s; ran out {sum(r['gave_up'] for r in mine)}, no answer {sum(r['none'] for r in mine)} "
              f"of {len(mine)}")
    reals = [r for r in results if r["group"] == "real"]
    pairs = list(zip(reals[::2], reals[1::2]))
    print(f"real questions: the decision changed in {sum(a['answer'] != b['answer'] for a, b in pairs)} of {len(pairs)}")
    (DATA / "thinkbench.json").write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
