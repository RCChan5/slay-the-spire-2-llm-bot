"""Plan the whole act's route at the start of each act (the user's map_pathing_guide.md, 2026-11-04).

The full map (every room and path, read by scrolling, see mapread.read_full_map) is a graph of rows from
the bottom to the boss. Every route from a start room to the top is listed with the facts the guide
plans around: elites, campfires (and whether one comes before the first elite), the easy hallway fights
(the first 3 normal fights in Act 1, 2 in Acts 2 and 3) and the hard ones after them, shops and when,
events, treasure, pivots (forks after the first elite) and stretches of hard fights with no campfire.
Each route is scored with the guide's decision rules (section 11) and the local LLM picks from the top 5
with the guide in front of it (pick_route).

The plan is followed room by room and re-planned at forks when things change: after an elite, when HP
drops below half, or when gold changes the shop plan (the guide's pivot rules, section 6).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import context as cx
from . import ideas, llm

HEAL_BELOW = 0.75  # the user's rule (2026-11-13): below 75% HP, head for a campfire and heal there
EASY_POOL = {1: 3, 2: 2, 3: 2}  # normal fights per act that come from the easy pool
ELITE_TARGET = {1: (3, 2), 2: (3, 2), 3: (2, 2)}  # (strong deck, weak deck)
RICH = 280  # gold from which a shop is worth a detour
MUST_SPEND = 500  # gold from which only routes with a shop are asked about, if the rules put one first
# HP lost per fight as a share of max HP: averages of 325 won fights in 34 runs up to 2026-12-29.
FIGHT_COST = {1: 0.08, 2: 0.17, 3: 0.18}
ELITE_COST = {1: 0.27, 2: 0.35, 3: 0.41}
ELITE_BAD = {1: 0.57, 2: 0.69, 3: 0.66}  # the worst quarter of the elites
ELITE_MIN = 0.45  # both elites reached with less were lost, the five reached with 45 to 60% were won
REST_HEAL = 0.3
MAX_ROUTES = 20000  # a safety cap on enumeration (real maps have a few hundred routes)


@dataclass
class Node:
    kind: str  # enemy, elite, rest, merchant, unknown, treasure, boss
    row: int  # 0 = the bottom row of the act
    x: float  # horizontal position (fraction of the window)
    up: list[int] = field(default_factory=list)  # nodes in the next row this one leads to


@dataclass
class State:
    act: int
    hp: int
    max_hp: int
    gold: int
    strong: bool  # deck clearly better than the starter (draft quality, AoE, scaling)
    fights_done: int = 0  # normal fights already taken this act
    elites_done: int = 0  # elites already taken this act


@dataclass
class Route:
    nodes: list[int]
    kinds: list[str]
    elites: int = 0
    rests: int = 0
    rest_before_elite: bool = False
    easy: int = 0
    hard: int = 0
    shops: list[int] = field(default_factory=list)  # step numbers of shops
    events: int = 0
    treasure: int = 0
    pivots: int = 0
    hard_stretch: bool = False  # 2+ hard fights between elites with no campfire
    first_rest: int | None = None  # rooms until the first campfire (1 = the next room)
    fights_before_rest: int = 0  # normal fights before the first campfire
    elites_before_rest: int = 0
    elite_hp: float | None = None  # expected share of HP on arrival at the first elite
    later_hp: list[float] = field(default_factory=list)  # and at the ones after it
    deadly: bool = False  # the fights before the first campfire or elite cost more HP than there is
    score: float = 0.0
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        seq = " > ".join(k.replace("merchant", "shop").replace("unknown", "?") for k in self.kinds)
        facts = [f"{self.elites} elite(s)", f"{self.rests} campfire(s)",
                 "campfire before the first elite" if self.rest_before_elite else "no campfire before the first elite",
                 f"{self.easy} easy + {self.hard} hard hallway fight(s)", f"{self.events} event(s)"]
        if self.shops:
            facts.append("shop at step " + ", ".join(str(s + 1) for s in self.shops))
        if self.treasure:
            facts.append(f"{self.treasure} treasure")
        facts.append(f"{self.pivots} pivot(s) after the first elite")
        if self.hard_stretch:
            facts.append("a stretch of 2+ hard fights with no campfire")
        if self.first_rest:
            facts.append(f"first campfire in {self.first_rest} room(s), after {self.fights_before_rest} fight(s) "
                         f"and {self.elites_before_rest} elite(s)")
        else:
            facts.append("no campfire")
        if self.elite_hp is not None and ideas.on("elitehp"):
            facts.append(f"about {self.elite_hp:.0%} HP on arrival at the first elite" + (
                f" (TOO LITTLE: no elite was won with less than {ELITE_MIN:.0%})" if self.elite_hp < ELITE_MIN else "")
                         + "".join(f", {hp:.0%} at the next" for hp in self.later_hp))
        return f"{seq}\n   {'; '.join(facts)}"


def first_rooms(rows: list[list[int]], cur: int, up: list[int], open_now: list[int], closed: bool) -> list[int]:
    """The rooms the route can begin with, from room cur. After a planned room could not be entered, the paths were read
    wrong: then the rooms that the screen shows as open count instead (run 8 planned the same closed room ten times)."""
    above = next((rows[k + 1] for k, row in enumerate(rows[:-1]) if cur in row), [])
    really = [i for i in above if i in open_now]
    return really if closed and really else up


def routes_from(nodes: list[Node], starts: list[int]) -> list[list[int]]:
    """Every route from a start node to a node with nothing above it (the boss row)."""
    out: list[list[int]] = []

    def walk(i: int, path: list[int]):
        if len(out) >= MAX_ROUTES:
            return
        path = path + [i]
        if not nodes[i].up:
            out.append(path)
            return
        for j in nodes[i].up:
            walk(j, path)

    for s in starts:
        walk(s, [])
    return out


def expect(r: Route, st: State) -> None:
    """The HP to expect at each elite, from what fights have cost on average and the user's 75% campfire rule."""
    hp = st.hp / max(1, st.max_hp)
    healed = False
    for k in r.kinds:
        if k == "elite":
            if r.elite_hp is None:
                r.elite_hp = round(hp, 2)
            else:
                r.later_hp.append(round(hp, 2))
            healed = True  # what kills on the way to the first elite counts as deadly, the route is planned again after it
            hp = max(hp - ELITE_COST.get(st.act, 0.41), 0.05)
        if k == "enemy":
            hp -= FIGHT_COST.get(st.act, 0.18)
            r.deadly |= hp <= 0 and not healed
            hp = max(hp, 0.05)
        elif k == "rest":
            healed = True
            hp += REST_HEAL if hp < HEAL_BELOW else 0.0
            hp = min(hp, 1.0)


def facts(nodes: list[Node], path: list[int], st: State) -> Route:
    kinds = [nodes[i].kind for i in path]
    r = Route(path, kinds)
    fights = st.fights_done
    pool = EASY_POOL.get(st.act, 2)
    seen_elite = st.elites_done > 0
    hard_since_rest = 0
    for step, i in enumerate(path):
        k = nodes[i].kind
        if k == "enemy":
            fights += 1
            if fights <= pool:
                r.easy += 1
            else:
                r.hard += 1
                hard_since_rest += 1
                if hard_since_rest >= 2:
                    r.hard_stretch = True
        elif k == "elite":
            if not seen_elite and r.rests and r.elites == 0:
                r.rest_before_elite = True
            r.elites += 1
            seen_elite = True
            hard_since_rest = 0
        elif k == "rest":
            r.rests += 1
            hard_since_rest = 0
            if r.first_rest is None:
                r.first_rest = step + 1
        elif k == "merchant":
            r.shops.append(step)
        elif k == "unknown":
            r.events += 1
        elif k == "treasure":
            r.treasure += 1
        if seen_elite and len(nodes[i].up) > 1:
            r.pivots += 1
        if r.first_rest is None:
            if k == "enemy":
                r.fights_before_rest += 1
            elif k == "elite":
                r.elites_before_rest += 1
    expect(r, st)
    return r


def rich(gold: int) -> float:
    """What a shop on the route is worth more with much gold: gold left at the end of the run is lost. (Run 8 of
    2026-12-22 died with 1000 on a route without a shop, 12 points ahead of one that had it; run 10 with 416, after
    passing by a shop with 323.) From RICH on it buys about as much as an elite gives."""
    return 0.0 if gold < RICH else min(16.0, 6.0 + (gold - RICH) / 25)


def score(r: Route, st: State) -> Route:
    """The guide's decision rules (section 11) as points. Thresholds are the guide's bot notes."""
    strong_t, weak_t = ELITE_TARGET.get(st.act, (2, 2))
    target = strong_t if st.strong else weak_t
    hp_ratio = st.hp / max(1, st.max_hp)
    elites = r.elites + st.elites_done
    s = 0.0
    notes = []
    # Elites: the main source of power, up to the act's target.
    s += 6.0 * min(elites, target) - 3.0 * max(0, elites - target)
    if elites < 2 and st.act in (1, 2):
        s -= 10.0  # hard constraint 1: fewer than 2 elites in Acts 1 and 2
        notes.append("fewer than 2 elites")
    if hp_ratio < 0.4 and r.elites and not r.rest_before_elite:
        s -= 6.0
        notes.append("low HP and no campfire before the elite")
    # Campfires: one before the first elite is ideal (an upgrade lands on the card that wins it).
    s += 2.0 * min(r.rests, 3) + (4.0 if r.rest_before_elite else 0.0)
    # Hallway fights: the easy ones are cheap cards, hard ones cost HP for only a card.
    s += 1.5 * r.easy - 2.5 * r.hard
    if r.hard_stretch:
        s -= 6.0  # hard constraint 2
        notes.append("2+ hard fights without a campfire")
    # Events are strong in STS2, more so in Act 1.
    s += (2.0 if st.act == 1 else 1.2) * r.events
    s += 3.0 * r.treasure
    # Shops by timing and gold (section 5).
    for step in r.shops:
        if st.act == 1:
            s += 2.0 if step <= 4 else -0.5
        elif st.act == 2:
            s += 3.0 if st.gold >= RICH else (1.0 if step >= 8 else 0.0)
        else:
            s += 1.0 + 0.2 * step  # Act 3: the furthest shop spends all the gold
    if r.shops:
        s += rich(st.gold)
    elif st.gold >= RICH:
        notes.append(f"no shop for the {st.gold} gold")
    # Below 75% HP (the user's rule): reach a campfire soon, with as few fights as possible on the way.
    # The lower the HP, the more it counts.
    if hp_ratio < HEAL_BELOW:
        need = 1.0 + 4.0 * (HEAL_BELOW - hp_ratio)  # 1 at 75%, 2.5 at about 40%
        if r.first_rest:
            s += need * max(0.0, 14.0 - 3.0 * r.first_rest)
        else:
            s -= need * 8.0
            notes.append("no campfire while HP is low")
        s -= need * (3.0 * r.fights_before_rest + 9.0 * r.elites_before_rest)
        if r.elites_before_rest:
            notes.append("an elite before healing")
    # An elite that is reached too weak ends the run, whatever it would have given (floor 42, 2026-12-29: 35/86 HP).
    if ideas.on("elitehp") and r.elite_hp is not None:
        bad = ELITE_BAD.get(st.act, 0.66)
        s -= 60.0 * max(0.0, bad - r.elite_hp)
        s -= 30.0 * sum(max(0.0, bad - hp) for hp in r.later_hp)  # less sure, and planned again before it
        if r.elite_hp < ELITE_MIN:
            notes.append(f"about {r.elite_hp:.0%} HP at the first elite")
    # Pivots: an out after the first elite (hard constraint 3).
    s += 1.5 * min(r.pivots, 3)
    if r.pivots == 0 and r.elites >= 2 and not (st.strong and hp_ratio > 0.6):
        s -= 5.0  # hard constraint 4: no-pivot path only for a strong, healthy deck
        notes.append("no pivots")
    r.score = round(s, 1)
    r.notes = notes
    return r


def shop_first(nodes: list[Node], starts: list[int], st: State) -> Route | None:
    """The route that reaches a shop soonest; between equals fewer elites, then fewer fights on the way there,
    then the guide's score. None when no shop can be reached any more."""
    def way(r: Route):
        before = r.kinds[:r.shops[0]]
        return r.shops[0], before.count("elite"), before.count("enemy"), -r.score

    routes = [score(facts(nodes, p, st), st) for p in routes_from(nodes, starts)]
    return min((r for r in routes if r.shops), key=way, default=None)


def top_routes(nodes: list[Node], starts: list[int], st: State, n: int = 5) -> list[Route]:
    """The n best routes by score, each with a different sequence of room kinds. Routes that reach an elite with too little HP,
    or that the fights before a campfire would end, are left out while there are others."""
    scored = [score(facts(nodes, p, st), st) for p in routes_from(nodes, starts)]
    if ideas.on("elitehp"):
        scored = [r for r in scored if not r.deadly and (r.elite_hp is None or r.elite_hp >= ELITE_MIN)] or scored
    scored.sort(key=lambda r: -r.score)
    out, seen = [], set()
    for r in scored:
        key = tuple(r.kinds)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= n:
            break
    return out


# ---------- the LLM's pick
ROUTE_SYSTEM = """You plan the route through one act of Slay the Spire 2 for a bot playing the Ironclad, using the
map pathing guide below. You get the run's state and the best candidate routes (bottom to boss), each with
its facts. Choose the route that best follows the guide: elites up to the act's target, a campfire before
the first elite, the easy hallway fights and few hard ones, events, shops at the right time for the gold,
and pivots to bail out. Weigh the deck's strength and HP.

Reply with JSON only: {"route": <route number>, "reason": "<one or two short sentences>"}."""


def guide_text(act: int) -> str:
    """The parts of the map guide that matter for this act (the whole file is too long for every call)."""
    parts = [cx.map_guide_section(n) for n in ("1.", "3.", "6.", "11.")]
    parts.insert(2, cx.map_guide_section({1: "4.", 2: "7.", 3: "8."}.get(act, "4.")))
    parts.insert(3, cx.map_guide_section("5."))
    return "\n\n".join(p for p in parts if p)


def route_prompt(routes: list[Route], st: State, deck_note: str, notes: list[str] = ()) -> str:
    low = st.hp / max(1, st.max_hp) < HEAL_BELOW
    lines = [guide_text(st.act), "",
             *(["HP is below 75%: the player's rule is to head for a campfire and heal. Prefer the route that reaches "
                "a campfire soonest with the fewest fights (and no elite) before it.", ""] if low else []),
             *([f"{st.gold} gold is a lot, and it is worth nothing once the run ends. Do not save it for the next "
                "act: most runs so far died with hundreds of gold unspent, often to the boss of this act, which a relic, a "
                "potion and a better card would have helped to beat. Prefer a route with a shop unless the HP is too low to "
                "get there.", ""] if st.gold >= RICH and any(r.shops for r in routes) else []),
             f"Act {st.act}. HP {st.hp}/{st.max_hp}, gold {st.gold}. Deck: {deck_note} "
             f"({'strong' if st.strong else 'weak'} for now). Normal fights already taken this act: "
             f"{st.fights_done}; elites: {st.elites_done}."]
    at = len(lines)
    lines += ["", "Candidate routes:"]
    for k, r in enumerate(routes, 1):
        lines.append(f"{k}. {r.summary()}")
    from .brain import with_notes
    return "\n".join(with_notes(lines, at, notes))


@dataclass
class RoutePick:
    route: Route | None
    reason: str
    source: str  # "llm" or "rules"


def pick_route(routes: list[Route], st: State, deck_note: str, notes: list[str] = ()) -> RoutePick:
    if not routes:
        return RoutePick(None, "no route found", "rules")
    if len(routes) == 1:
        return RoutePick(routes[0], "the only route", "rules")
    if st.gold >= MUST_SPEND and routes[0].shops:  # run 13: 700 gold, and Qwen4 passed the shop by for a second elite
        routes = [r for r in routes if r.shops]
        if len(routes) == 1:
            return RoutePick(routes[0], f"the only one of these routes with a shop for the {st.gold} gold", "rules")
    ans = llm.ask(ROUTE_SYSTEM, route_prompt(routes, st, deck_note, notes), kind=f"route, act {st.act}",
                  options={**llm.OPTIONS, "num_predict": 200}, careful="route" in llm.CAREFUL_FOR)
    if isinstance(ans, dict):
        try:
            k = int(ans.get("route"))
        except (TypeError, ValueError):
            k = 0
        if 1 <= k <= len(routes):
            return RoutePick(routes[k - 1], str(ans.get("reason", ""))[:300], "llm")
    return RoutePick(routes[0], "highest score by the guide's rules (the LLM gave no usable answer)", "rules")


def should_replan(st: State, last: State | None, came_from: str, ahead: list[str] = ()) -> str | None:
    """Why the route should be planned again at this fork, or None to keep following it. ahead: the kinds of its rooms to come."""
    if last is None:
        return "no plan yet"
    if came_from == "elite":
        return "after an elite"
    if st.hp / max(1, st.max_hp) < HEAL_BELOW <= last.hp / max(1, last.max_hp):
        return "HP fell below 75%: heading for a campfire"
    if st.hp / max(1, st.max_hp) < 0.4 <= last.hp / max(1, last.max_hp):
        return "HP fell below 40%"
    if (st.gold >= RICH) != (last.gold >= RICH):
        return "gold changed the shop plan"
    if st.gold >= max(RICH, last.gold + 200):  # a treasure or an event paid out
        return "much more gold"
    if ideas.on("elitehp") and st.hp < last.hp and "elite" in ahead:
        r = Route([], list(ahead))
        expect(r, st)
        if r.elite_hp < ELITE_MIN:
            return "too little HP for the elite ahead"
    return None
