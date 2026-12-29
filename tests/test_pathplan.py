"""Route planning on a made-up act map (run: python -m tests.test_pathplan)."""

import sys

from stsbot import llm, pathplan as pp

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


# Two lanes from the bottom to a campfire row, with a crossing in the middle.
#   row 0: A enemy        B enemy
#   row 1: C enemy        D unknown
#   row 2: E enemy        F rest
#   row 3: G enemy        H elite
#   row 4: I elite        J rest      (G can cross to J, H to I)
#   row 5: K rest
kinds = ["enemy", "enemy", "enemy", "unknown", "enemy", "rest", "enemy", "elite", "elite", "rest", "rest"]
ups = [[2], [3], [4], [5], [6], [7], [8, 9], [8, 9], [10], [10], []]
nodes = [pp.Node(k, 0, 0.0, list(u)) for k, u in zip(kinds, ups)]
st = pp.State(act=1, hp=70, max_hp=80, gold=99, strong=False)

routes = pp.routes_from(nodes, [0, 1])
check("every route is found", len(routes), 4)
check("routes end at the top", all(r[-1] == 10 for r in routes), True)

left = pp.facts(nodes, [0, 2, 4, 6, 8, 10], st)
check("four enemies: three easy, one hard", (left.easy, left.hard), (3, 1))
check("left lane has no campfire before its elite", left.rest_before_elite, False)
right = pp.facts(nodes, [1, 3, 5, 7, 8, 10], st)
check("right lane: campfire before the first elite", right.rest_before_elite, True)
check("two elites counted", right.elites, 2)
check("an event counted", right.events, 1)
check("a fork after the first elite is a pivot", right.pivots >= 1, True)

hard = pp.facts(nodes, [0, 2, 4, 6, 8, 10], pp.State(1, 70, 80, 99, False, fights_done=2))
check("fights already taken make later ones hard", (hard.easy, hard.hard), (1, 3))
check("two hard fights in a row with no campfire are flagged", hard.hard_stretch, True)

best = pp.top_routes(nodes, [0, 1], st)
check("the guide's shape wins: campfire before two elites", best[0].nodes, [1, 3, 5, 7, 8, 10])
check("routes with the same rooms are listed once", len({tuple(r.kinds) for r in best}), len(best))
check("summary names the facts", "campfire before the first elite" in best[0].summary(), True)
check("act 2 guide section is used for act 2", "Act 2 rules" in pp.guide_text(2), True)

answers = []
real = llm.ask
llm.ask = lambda system, user, model=None, kind="", options=None, careful=False: answers.pop(0) if answers else None
answers[:] = [{"route": 2, "reason": "safer"}]
p = pp.pick_route(best, st, "starter")
check("the LLM's pick is used", (p.source, p.route is best[1]), ("llm", True))
answers[:] = [{"route": 9}]
check("a pick out of range falls back to the best score", pp.pick_route(best, st, "starter").source, "rules")
answers[:] = [None]
check("no answer: the best score", pp.pick_route(best, st, "starter").route is best[0], True)
llm.ask = real

last = pp.State(1, 70, 80, 99, False)
check("after an elite: re-plan", pp.should_replan(pp.State(1, 60, 80, 99, False), last, "elite"), "after an elite")
check("HP falls below half: re-plan", pp.should_replan(pp.State(1, 35, 80, 99, False), last, "enemy"),
      "HP fell below 75%: heading for a campfire")
check("gold reaches the shop plan: re-plan", pp.should_replan(pp.State(1, 70, 80, 300, False), last, "enemy"),
      "gold changed the shop plan")
check("nothing changed: keep the plan", pp.should_replan(pp.State(1, 66, 80, 120, False), last, "enemy"), None)

low = pp.State(act=1, hp=40, max_hp=80, gold=99, strong=False)
r_left = pp.facts(nodes, [0, 2, 4, 6, 8, 10], low)
r_right = pp.facts(nodes, [1, 3, 5, 7, 8, 10], low)
check("rooms until the first campfire", (r_left.first_rest, r_right.first_rest), (6, 3))
check("fights before the first campfire", (r_left.fights_before_rest, r_left.elites_before_rest), (4, 1))
check("low HP: the route reaching a campfire soonest wins", pp.top_routes(nodes, [0, 1], low)[0].nodes[:3], [1, 3, 5])
check("low HP scores the early campfire higher than at full HP",
      pp.score(pp.facts(nodes, [1, 3, 5, 7, 8, 10], low), low).score > pp.score(pp.facts(nodes, [0, 2, 4, 6, 8, 10], low), low).score, True)
check("the prompt says to head for a campfire below 75%", "head for a campfire" in pp.route_prompt(pp.top_routes(nodes, [0, 1], low), low, "x"), True)
check("no such line at full HP", "head for a campfire" in pp.route_prompt(best, st, "x"), False)
check("dropping below 40% also re-plans", pp.should_replan(pp.State(1, 30, 80, 99, False), pp.State(1, 50, 80, 99, False), "enemy"),
      "HP fell below 40%")

# The nearest shop first: rows A(0) B(1) / C shop behind an elite, D shop behind an event / E shop straight away later.
shop_nodes = [pp.Node(k, 0, 0.0, u) for k, u in (("enemy", [1, 2, 3]), ("elite", [4]), ("unknown", [4]), ("enemy", [5]),
                                                 ("merchant", [6]), ("rest", [6]), ("merchant", []))]
r = pp.shop_first(shop_nodes, [0], st)
check("the nearest shop, past the event instead of the elite", (r.nodes, r.shops[0]), ([0, 2, 4, 6], 2))
check("no shop ahead", pp.shop_first(nodes, [0, 1], st), None)

# A path read wrong: room 2 looks connected, but only room 1 can be entered (run 8, floor 29).
rows = [[0], [1, 2], [3]]
check("the paths decide, until a planned room was closed", [pp.first_rooms(rows, 0, [1, 2], [1], n) for n in (False, True)], [[1, 2], [1]])
check("nothing open was read: the paths again", pp.first_rooms(rows, 0, [1, 2], [], True), [1, 2])

# Much gold (run 8 of 2026-12-22): the left lane has two elites and a rest, the right one a shop instead of them.
lanes = [pp.Node(k, 0, 0.0, u) for k, u in (("enemy", [1, 2]), ("rest", [3]), ("merchant", [4]), ("elite", [5]), ("unknown", [5]), ("rest", []))]


def way(gold, hp=70):
    s = pp.State(2, hp, 80, gold, False, elites_done=1)
    return pp.top_routes(lanes, [0], s)[0].kinds[1], "gold is a lot" in pp.route_prompt(pp.top_routes(lanes, [0], s), s, "x")


check("little gold: the elite; much gold: the shop", [way(100), way(830)], [("rest", False), ("merchant", True)])
check("without a shop on the map nothing is said", "gold is a lot" in pp.route_prompt(best, pp.State(1, 70, 80, 830, False), "x"), False)
check("a treasure of 600 gold: re-plan", [pp.should_replan(pp.State(2, 70, 80, g, False), pp.State(2, 70, 80, 300, False), "treasure")
      for g in (830, 340)], ["much more gold", None])

def picked(gold):
    """Qwen4 asks for the route without a shop: (whether the one taken has a shop, how many times it was asked)."""
    s, asked = pp.State(2, 70, 80, gold, False, elites_done=1), []
    routes = pp.top_routes(lanes, [0], s)
    no_shop = next(k for k, r in enumerate(routes, 1) if not r.shops)
    real, llm.ask = llm.ask, lambda *a, **k: asked.append(1) or {"route": no_shop, "reason": "more elites"}
    out = pp.pick_route(routes, s, "x")
    llm.ask = real
    return bool(out.route.shops), len(asked)


check("run 13: with 500 gold or more a shop is not passed by", [picked(g) for g in (100, 830)], [(False, 1), (True, 0)])

import numpy as np
from stsbot.mapfull import team_mark
base = np.full((1440, 2560, 3), (110, 140, 160), np.uint8)  # parchment
img = base.copy()
img[700:740, 1345:1385] = (40, 40, 220)  # a red vote mark beside the room at (0.5, 0.5)
check("a new colourful mark beside a room counts", team_mark(base, img, 0.5, 0.5) > 1000, True)
check("the same mark is not near another room", team_mark(base, img, 0.2, 0.5), 0)
pulse = base.copy()
pulse[710:730, 1270:1290] = (30, 30, 30)  # the room icon itself pulsing (dark, inside the ring)
check("the room's own pulsing icon does not count", team_mark(base, pulse, 0.5, 0.5), 0)

# A path is dots all the way; the ring and the arrow of the room the player is in are not one (runs 8 and 10).
import cv2
from stsbot.mapread import Room, path_dots
page = np.full((1080, 1920, 3), (110, 140, 160), np.uint8)
here = Room("enemy", 0.5, 0.6, 1.0, visited=True)
there, nowhere = Room("elite", 0.56, 0.46, 1.0), Room("enemy", 0.5, 0.46, 1.0)
cv2.circle(page, (960, 648), 42, (30, 30, 30), 8)  # the ring
cv2.rectangle(page, (945, 590), (975, 615), (30, 30, 200), -1)  # the arrow
for t in np.linspace(0, 1, 14):
    cv2.circle(page, (int(960 + 115 * t), int(648 - 151 * t)), 5, (40, 40, 40), -1)
check("ring and arrow make no path, dots do", [path_dots(page, here, r) >= 0.3 for r in (nowhere, there)], [False, True])
check("without knowing the ring it looked like one", path_dots(page, Room("enemy", 0.5, 0.6, 1.0), nowhere) >= 0.3, True)
check("323 gold (run 10): a shop counts as much as an elite", (pp.rich(279), 6 <= pp.rich(323) < 9, pp.rich(1000)), (0.0, True, 16.0))

# Floor 36, 2026-12-29: 20/86 HP, and the route led through one campfire into an elite of 300 HP, past two routes without one
kinds = ["unknown", "enemy", "rest", "treasure", "elite", "rest", "treasure", "enemy", "rest"]
ups = [[1], [2, 5], [3], [4], [8], [6], [7], [8], []]
act3 = [pp.Node(k, 0, 0.0, u) for k, u in zip(kinds, ups)]


def elite(hp, **more):
    return "elite" in pp.top_routes(act3, [0], pp.State(3, hp, 86, 9, True, **more))[0].kinds


check("the elite only with enough HP", [elite(hp) for hp in (20, 86)], [False, True])
check("about 35% HP at the elite, as it was", pp.facts(act3, [0, 1, 2, 3, 4, 8], pp.State(3, 20, 86, 9, True)).elite_hp, 0.35)
only = pp.top_routes(act3, [3], pp.State(3, 20, 86, 9, True))
check("no way around the elite: still a route, and it says so", (len(only), "TOO LITTLE" in only[0].summary()), (1, True))
check("two fights at 20/86 before the campfire are deadly", pp.facts(act3, [7, 1, 2], pp.State(3, 20, 86, 9, True)).deadly, True)
check("less HP than planned, an elite ahead: re-plan", [pp.should_replan(pp.State(3, hp, 86, 9, True), pp.State(3, 60, 86, 9, True),
      "enemy", ["enemy", "elite"]) for hp in (50, 58)], ["too little HP for the elite ahead", None])
two = [pp.Route([], [{"E": "enemy", "R": "rest", "L": "elite", "?": "unknown"}[k] for k in way]) for way in ("EE?RL??EL", "EE??LR?RL")]
for r in two:
    pp.expect(r, pp.State(2, 82, 82, 333, True))
check("the second elite too: a campfire between them", [(r.elite_hp, r.later_hp) for r in two], [(0.96, [0.44]), (0.66, [0.91])])
pp.ideas.off.add("elitehp")
check("switched off: as before", elite(20), True)
pp.ideas.off.discard("elitehp")

print(f"test_pathplan: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
