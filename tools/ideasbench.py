"""Does each new kind of help make Qwen4's decisions better? (ideas.py: lookahead with patterns, rules, boss, campfire)

    python -m tools.ideasbench --make             # makes the questions, no model; minutes of processor time
    python -m tools.ideasbench [--minutes 9]      # asks the model each question without and with the help
    python -m tools.ideasbench --settings         # the fights only, with other settings of the model
    python -m tools.ideasbench --hard             # elites and bosses of acts 2 and 3 with few HP: thinking or not
    python -m tools.ideasbench --order            # the fights only, with and without "order": quality, seconds to the first word

The questions come from made-up fights of the simulator (lookahead.Fight: the game's cards and monsters from context/, no
relics, few powers). Each answer is scored by playing on: what it costs in HP, or in chances to finish the act, compared
with the best answer there was. 0 is perfect. The names and numbers are in tools/ideasbench.json.
Ask only while the bot is stopped: they share the model. It asks one question at a time and stops by itself before the
time is up. Results: data/ideasbench.json.
"""

import argparse
import json
import random
import signal
import tempfile
import time
from multiprocessing import Pool
from pathlib import Path

from stsbot import brain, context as cx, ideas, llm, lookahead as la
from stsbot.campfire import upgrade_order
from stsbot.draft import Deck, DeckCard
from stsbot.foresee import Foresight, Seen, _enter
from stsbot.notes import Notes
from stsbot.planner import Action, Plan, plan_turn
from stsbot.screen import Offer

FILE = Path(__file__).with_suffix(".json")
DATA = llm.DATA
BASE = ["Strike"] * 4 + ["Defend"] * 4
DECKS = [BASE + ["Bash", "Pommel Strike", "Shrug It Off", "Twin Strike"],
         BASE + ["Bash", "Anger", "Thunderclap", "Iron Wave", "True Grit"],
         BASE + ["Bash+", "Inflame", "Twin Strike", "Pommel Strike", "Taunt", "Shrug It Off"],
         BASE + ["Bash", "Body Slam", "Shrug It Off", "Shrug It Off", "Taunt", "Iron Wave", "Uppercut"],
         BASE + ["Bash", "Whirlwind", "Bludgeon", "Hemokinesis", "Shrug It Off", "Breakthrough", "Impervious"]]
NORMAL = [["Mawler"], ["Fogmog"], ["Nibbit", "Nibbit"], ["Calcified Cultist", "Damp Cultist"], ["Fossil Stalker"]]
ELITE = [["Byrdonis"], ["Bygone Effigy"], ["Terror Eel"], ["Skulking Colony"]]
BOSSES = ["Vantom", "Kin Priest", "Waterfall Giant"]
NEXT_ACT = [["Hunter Killer"], ["Spiny Toad"], ["Tunneler"], ["Entomancer"]]
# --hard: decks as they are late in a run, against what the simulator knows well enough to play on
HARD_FILE = FILE.with_name("hardbench.json")
LATE = ["Strike"] * 2 + ["Defend"] * 3
HARD_DECKS = [LATE + ["Bash+", "Inflame+", "Demon Form", "Twin Strike+", "Pommel Strike+", "Shrug It Off+", "Shrug It Off", "Impervious",
                      "Uppercut+", "Bludgeon", "Taunt+", "Battle Trance"],
              LATE + ["Bash+", "Barricade", "Body Slam+", "Shrug It Off+", "Shrug It Off+", "Impervious+", "Taunt", "Iron Wave+",
                      "True Grit+", "Battle Trance", "Flame Barrier", "Uppercut"],
              LATE + ["Bash", "Whirlwind+", "Thunderclap+", "Inflame", "Hemokinesis+", "Breakthrough+", "Offering", "Shrug It Off+",
                      "Flame Barrier+", "Pommel Strike", "Bludgeon+"]]
HARD = [["Crusher", "Rocket"], ["Knowledge Demon"], ["The Insatiable"], ["Queen"], ["Test Subject"], ["Aeonglass"],
        ["Entomancer"], ["Infested Prism"], ["Mecha Knight"], ["Soul Nexus"], ["Flail Knight", "Spectral Knight", "Magi Knight"],
        ["Living Shield", "Turret Operator"], ["Hunter Killer"], ["Louse Progenitor"]]
OFFERS = ["Bludgeon", "Whirlwind", "Shrug It Off", "Inflame", "Demon Form", "Impervious", "Uppercut", "Body Slam",
          "Thunderclap", "Iron Wave", "Taunt", "Pommel Strike", "Twin Strike", "Breakthrough", "Hemokinesis", "Anger"]


def new_fight(deck, foes, hp, rng):
    fs = []
    for n in foes:
        m = cx.monster(n)
        size = rng.randint(m["hp"]["min"], m["hp"]["max"])
        first = sorted(_enter(m, m["state_machine"]["initial"]))
        fs.append(la.Foe(m, size, size, rng.choice(first) if first else None))
    draw = list(deck)
    rng.shuffle(draw)
    f = la.Fight({n: la.card_rule(n) for n in deck}, fs, rng, hp, 80, draw)
    f.start_turn()
    return f


def play(deck, foes, hp, seed):
    """HP left after the fight with the planner playing, 0: died."""
    f = new_fight(deck, foes, hp, random.Random(seed))
    for _ in range(120):
        if f.over:
            break
        f.follow(plan_turn(f.view()))
    return max(0, f.hp) if f.over else 0


def tracked(names):
    return Deck([DeckCard(n, str(cx.card(n)["type"]).title(), cx.card(n)["text"], cx.card(n).get("cost")) for n in names])


# ---------- making the questions
def fight_point(seed):
    """A turn of a made-up fight in which it matters what is played."""
    rng = random.Random(seed)
    deck, foes = rng.choice(DECKS), rng.choice(NORMAL + ELITE + [[b] for b in BOSSES])
    f, turn = new_fight(deck, foes, rng.randint(35, 75), rng), rng.randint(1, 5)
    for _ in range(60):
        if f.over:
            return None
        if f.turn >= turn:
            break
        f.follow(plan_turn(f.view()))
    q = {"seed": seed, "deck": deck, "foes": foes, "turn": f.turn, "hand": len(f.hand)}
    costs = [cost(f, p) for p in la.choices(f.view(), options_of(f)[1])]
    return q if len(costs) > 1 and max(costs) - min(costs) >= 3 else None


def hard_point(seed):
    """The same late in a run: a strong enemy, few HP."""
    rng = random.Random(seed)
    q = {"seed": seed, "deck": rng.choice(HARD_DECKS), "foes": HARD[seed % len(HARD)], "hp": rng.randint(12, 45)}
    f, turn = new_fight(q["deck"], q["foes"], q["hp"], random.Random(seed)), rng.randint(1, 5)
    for _ in range(60):
        if f.over:
            return None
        if f.turn >= turn:
            break
        f.follow(plan_turn(f.view()))
    q |= {"turn": f.turn, "hand": len(f.hand)}
    costs = [cost(f, p) for p in la.choices(f.view(), options_of(f)[1])]
    return q if len(costs) > 1 and max(costs) - min(costs) >= 3 else None


def options_of(f):
    c, options = f.view(), []
    return plan_turn(c, options), options


def cost(f, plan, n=40):
    return sum(la.play_on(f, plan, random.Random(9000 + k))[0] for k in range(n)) / n


def rebuild(q):
    """The fight of a question again, and what an onlooker knows of the enemies' moves."""
    rng = random.Random(q["seed"])
    if "hp" not in q:  # the easier questions say it by their seed
        rng.choice(DECKS), rng.choice(NORMAL + ELITE + [[b] for b in BOSSES])
    f = new_fight(q["deck"], q["foes"], q["hp"] if "hp" in q else rng.randint(35, 75), rng)
    if "hp" not in q:
        rng.randint(1, 5)
    fs = Foresight(cx.monster)
    while True:
        c = f.view()
        fs.look(c.turn, [Seen(q["foes"][i], e.max_hp, e.hp, e.intent_damage, e.intent_hits, f.foes[i].strength, False, i / 5)
                         for i, e in enumerate(c.enemies)], c.hp, c.block)
        if f.turn >= q["turn"]:
            return f, fs
        f.follow(plan_turn(c))


def act_value(deck, hp, rooms, boss, seed):
    """Going on from here to the end of the act: 0 if it ends in death, else 40 and what two fights of the next act,
    begun with full HP, leave."""
    for i, room in enumerate(rooms + [boss]):
        if room == "rest":  # there is always a campfire before the boss
            hp = min(80, hp + 24)
            continue
        rng = random.Random(seed * 100 + i)
        foes = [boss] if room == boss else rng.choice(ELITE if room == "elite" else NORMAL)
        hp = play(deck, foes, hp, seed * 100 + i)
        if hp <= 0:
            return 0
    return 40 + sum(play(deck, NEXT_ACT[(seed + k) % 4], 80, seed * 100 + 50 + k) for k in range(2)) / 4


def camp_case(seed):
    rng = random.Random(seed)
    deck, hp, boss = rng.choice(DECKS), rng.randrange(60, 80, 2), rng.choice(BOSSES)
    rooms = [rng.choice(["enemy", "enemy", "elite"]) for _ in range(rng.randint(0, 3))]
    rooms += ["rest"] if rooms else []  # none: this is the campfire before the boss
    cards = upgrade_order(tracked(deck), 10)[:8]
    value = {}
    for c in cards:
        up = list(deck)
        up[up.index(c)] += "+"
        value[c] = sum(act_value(up, hp, rooms, boss, s) for s in range(60)) / 60
    return {"seed": seed, "deck": deck, "hp": hp, "boss": boss, "rooms": rooms, "cards": cards,
            "value": {k: round(v, 1) for k, v in value.items()}}


def pick_case(seed):
    rng = random.Random(seed)
    deck, boss, offers = rng.choice(DECKS), BOSSES[seed % 3], rng.sample(OFFERS, 3)
    rooms = ["enemy", "elite", "rest"]
    value = {o or "skip": sum(act_value(deck + ([o] if o else []), 64, rooms, boss, s) for s in range(80)) / 80
             for o in offers + [None]}
    return {"seed": seed, "deck": deck, "boss": boss, "offers": offers, "value": {k: round(v, 1) for k, v in value.items()}}


def matters(q):
    return max(q["value"].values()) - min(q["value"].values()) >= 4


def make_hard():
    with Pool() as pool:
        found = [q for q in pool.imap(hard_point, range(7000, 7000 + 20 * len(HARD))) if q]
    each = {}
    for q in found:  # up to three against each enemy, the first ones first
        each.setdefault(tuple(q["foes"]), []).append(q)
    fights = [qs[k] for k in range(3) for qs in each.values() if len(qs) > k][:30]
    HARD_FILE.write_text(json.dumps({"fights": fights}, indent=1), encoding="utf-8")
    print(f"{len(fights)} fights -> {HARD_FILE}")


def make(args):
    with Pool() as pool:
        fights = [q for q in pool.imap(fight_point, range(4000, 4000 + 6 * args.fights)) if q][:args.fights]
        # only questions in which the answer matters
        camps = [q for q in pool.map(camp_case, range(5000, 5000 + 2 * args.camps), chunksize=1) if matters(q)][:args.camps]
        picks = [q for q in pool.map(pick_case, range(6000, 6000 + 2 * args.picks), chunksize=1) if matters(q)][:args.picks]
    FILE.write_text(json.dumps({"fights": fights, "camps": camps, "picks": picks}, indent=1), encoding="utf-8")
    print(f"{len(fights)} fights, {len(camps)} campfires, {len(picks)} card picks -> {FILE}")


# ---------- asking
def ask_fight(q, on, build_plan=""):
    f, fs = rebuild(q)
    c, names = f.view(), q["foes"]
    for i, e in enumerate(c.enemies):
        e.statuses.update({k: v for k, v in (("Strength", f.foes[i].strength), ("Weak", f.foes[i].weak)) if v})
        e.coming = fs.coming(i) if "patterns" in on else ""
    best, options = options_of(f)
    if "lookahead" in on:
        options = la.ranked(c, options, tracked(q["deck"]).cards, [fs.states(i) for i in range(len(names))], names, 7)
        best = options[0]
    costs = [cost(f, p) for p in la.choices(f.view(), options_of(f)[1])]
    if "simulator" in on or "trust" in on and brain.simulator_sure(c, options):  # what is played when Qwen4 is not asked, or gives no answer
        return max(0.0, cost(f, best) - min(costs)), " > ".join(c.hand[a.card].name for a in best.actions) or "end turn"
    ch = brain.decide_fight(c, options, names, [], best, build_plan=build_plan)
    if ch.source != "llm":
        return None
    actions, hand = [] if ch.action is None else [ch.action], [h.name for h in c.hand]
    used = {a.card for a in actions}
    for step in ch.rest:
        i = next((i for i, n in enumerate(hand) if n == step[0] and i not in used), None)
        if i is not None:
            used.add(i)
            actions.append(Action(i, step[1]))
    said = Plan(actions)
    mine = cost(f, said)
    return max(0.0, mine - min(costs)), " > ".join(hand[a.card] for a in actions) or "end turn"


def ask_pick(q, on):
    deck, notes = tracked(q["deck"]), Notes()
    notes.boss = [1, q["boss"]]
    offers = []
    for i, n in enumerate(q["offers"]):
        d = cx.card(n)
        offers.append(Offer(n, d.get("cost"), str(d["type"]).title(), d["text"], 0.3 + 0.2 * i, 0.4))
    p = brain.decide_pick(offers, deck, 10, "flexible", None, True, 64, 80, None, notes=notes.run_lines())
    if p.source != "llm":
        return None
    said = "skip" if p.pick is None else q["offers"][p.pick]
    return max(q["value"].values()) - q["value"][said], said


def ask_camp(q, on):
    deck, notes = tracked(q["deck"]), Notes()
    notes.boss = [1, q["boss"]]
    if "campfire" not in on:
        said = q["cards"][0]
    else:
        said, _ = brain.decide_upgrade(q["cards"], deck, 10, "flexible", None, q["hp"], 80, q["rooms"] + ["boss"],
                                       notes.run_lines())
        if said is None:
            return None
    return max(q["value"].values()) - q["value"][said], said


SETS = {"fights": (ask_fight, [("none", ()), ("lookahead", ("patterns", "lookahead")),
                               ("lookahead+rules", ("patterns", "lookahead", "rules")),
                               ("no Qwen4", ("patterns", "lookahead", "simulator")),
                               ("Qwen4 if close", ("patterns", "lookahead", "rules", "trust"))]),
        "picks": (ask_pick, [("none", ()), ("boss", ("boss",)), ("rules", ("rules",))]),
        "camps": (ask_camp, [("fixed order", ()), ("Qwen4", ("campfire", "boss", "rules"))])}


HELP = ("patterns", "lookahead", "rules")
# What is tried with --settings: (options, thinking). Qwen4's makers recommend the second for thinking
# and the last for no thinking (recipes.vllm.ai/Qwen/Qwen4-35B-A3B).
SETTINGS = {"as now": ({}, None),
            "recommended": ({"temperature": 1.0, "top_p": 0.95, "top_k": 20}, None),
            "no thinking": (llm.QUICK, False)}


def use(setting: str, options: dict, think: dict):
    """Ask with one of SETTINGS from now on. options, think: what the bot uses."""
    more, thinking = SETTINGS[setting]
    llm.OPTIONS = {**options, **more}
    llm.THINK = think if thinking is None else {m: thinking for m in think}


def order_test(questions, end):
    """Each fight question as the bot asks it and with "order", and then the question of the turn after, whose start Ollama may
    still have from the one before. The seconds to the first word tell whether it does."""
    plan = next((p for b in brain.builds() if (p := cx.build_section(b, "In fights"))), "")
    arms, rows = {"as now": HELP, "order": (*HELP, "order")}, []
    try:
        for n, q in enumerate(questions):
            row = {}
            for arm in sorted(arms, reverse=bool(n % 2)):  # in turns, so that neither gains from being second
                if time.time() + 3 * llm.TIMEOUT > end:
                    raise TimeoutError
                ideas.off = {i for i in ideas.NAMES if i not in arms[arm]}
                got = ask_fight(q, arms[arm], plan)
                r = {"seed": q["seed"], "arm": arm, "lost": got and round(got[0], 1), "seconds": llm.last["seconds"],
                     "first": llm.last["first"]}
                f, fs = rebuild(q)
                f.follow(options_of(f)[0])
                if got is None or f.over:
                    break
                c, (best, options) = f.view(), options_of(f)
                brain.decide_fight(c, options, q["foes"], [], best, build_plan=plan)
                if llm.last["error"] or not llm.last["first"]:
                    break
                row[arm] = {**r, "next_first": llm.last["first"], "next_seconds": llm.last["seconds"]}
                print(f"{q['seed']} {arm:7s} worse than best by {r['lost']}, first word {r['first']:.2f} s, "
                      f"a turn later {llm.last['first']:.2f} s", flush=True)
            if len(row) == len(arms):
                rows += row.values()
    except (KeyboardInterrupt, TimeoutError) as e:
        print("stopped early" if isinstance(e, KeyboardInterrupt) else "time is up", flush=True)
    for arm in arms:
        rs = [r for r in rows if r["arm"] == arm]
        if rs:
            mean = {k: sum(r[k] for r in rs) / len(rs) for k in ("lost", "first", "next_first", "seconds", "next_seconds")}
            print(f"{arm:7s} {len(rs)} questions: worse than the best answer by {mean['lost']:.2f}; first word after {mean['first']:.2f} s, "
                  f"a turn later {mean['next_first']:.2f} s; whole answers {mean['seconds']:.1f} and {mean['next_seconds']:.1f} s")
    DATA.mkdir(exist_ok=True)
    (DATA / "orderbench.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")


def stop(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--make", action="store_true")
    ap.add_argument("--minutes", type=float, default=9)
    ap.add_argument("--fights", type=int, default=30)
    ap.add_argument("--camps", type=int, default=16)
    ap.add_argument("--picks", type=int, default=18)
    ap.add_argument("--settings", action="store_true", help="the fights only, with other settings of the model")
    ap.add_argument("--order", action="store_true", help="the fights only, with the unchanging part of the question first")
    ap.add_argument("--hard", action="store_true", help="late, dangerous fights: with thinking and without (--make: make them)")
    args = ap.parse_args()
    if args.hard and args.make:
        return make_hard()
    if args.hard:
        SETS.clear()
        SETS["fights"] = (ask_fight, [(name, HELP) for name in ("as now", "no thinking")] + [("no Qwen4", ("patterns", "lookahead", "simulator"))])
    if args.settings:
        SETS.clear()
        SETS["fights"] = (ask_fight, [(name, HELP) for name in SETTINGS])
    if args.make:
        return make(args)
    signal.signal(signal.SIGTERM, stop)
    if trouble := llm.problem():
        raise SystemExit(trouble)
    llm.DATA = Path(tempfile.mkdtemp())  # keep these questions out of the dashboard's list
    llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"
    end = time.time() + args.minutes * 60
    llm.warm_up()
    if args.order:
        return order_test(json.loads(FILE.read_text(encoding="utf-8"))["fights"], end)
    ask, results, took, wrote = llm.ask, [], [], []
    options, think = llm.OPTIONS, llm.THINK

    def light(*a, **k):  # every question with the same short thinking, so that only the help differs
        ans = ask(*a, **{**k, "careful": False})
        took.append(llm.last["seconds"])
        wrote.append(llm.last["wrote"])
        return ans
    llm.ask = light
    data = {k: v for k, v in json.loads((HARD_FILE if args.hard else FILE).read_text(encoding="utf-8")).items() if k in SETS}
    # mixed, so that a run that ends early still says something about each
    order, rest = [], {k: list(v) for k, v in data.items()}
    while any(rest.values()):
        for s, n in (("fights", 2), ("picks", 1), ("camps", 1)):
            order += [(s, rest[s].pop(0)) for _ in range(min(n, len(rest.get(s, []))))]
    try:
        for s, q in order:
            fn, arms = SETS[s]
            for arm, on in arms:
                if time.time() + 2 * llm.TIMEOUT > end:
                    raise TimeoutError
                ideas.off = {n for n in ideas.NAMES if n not in on}
                took.clear(), wrote.clear()
                if arm in SETTINGS:
                    use(arm, options, think)
                got = fn(q, on)
                results.append({"set": s, "seed": q["seed"], "arm": arm, "lost": None if got is None else round(got[0], 1),
                                "said": got and got[1], "seconds": round(sum(took), 1), "wrote": sum(wrote)})
                r = results[-1]
                print(f"{s:6s} {q['seed']} {arm:16s} {r['seconds']:5.1f}s {r['wrote']:5} tokens  worse than best by {r['lost']}  {r['said']}",
                      flush=True)
    except (KeyboardInterrupt, TimeoutError) as e:
        print("stopped early" if isinstance(e, KeyboardInterrupt) else "time is up", flush=True)
    print()
    for s, (_, arms) in SETS.items():
        by = {a: {r["seed"]: r for r in results if r["set"] == s and r["arm"] == a} for a, _ in arms}
        seeds = [k for k in by[arms[0][0]] if all(k in by[a] and by[a][k]["lost"] is not None for a, _ in arms)]
        for a, _ in arms:
            rs = [by[a][k] for k in seeds]
            if rs:
                print(f"{s:6s} {a:16s} {len(rs)} questions: worse than the best answer by {sum(r['lost'] for r in rs) / len(rs):.2f} on "
                      f"average, best or close {sum(r['lost'] < 1 for r in rs)}, "
                      f"{sum(r['seconds'] for r in rs) / len(rs):.1f} s and {sum(r['wrote'] for r in rs) / len(rs):.0f} tokens each; no answer {sum(r['lost'] is None for r in by[a].values())}")
    DATA.mkdir(exist_ok=True)
    (DATA / ("hardbench.json" if args.hard else "settingsbench.json" if args.settings else "ideasbench.json")).write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
