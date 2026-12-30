"""The run review with a fake log and a stand-in model (run: python -m tests.test_review).
With --live the real local model reviews the fake run (files go to a temporary folder, never context/)."""

import sys
import tempfile
from pathlib import Path

from stsbot import brain, context as cx, llm, review
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def combat(turn, hp, enemies, plan, floor=5):
    return {"kind": "combat", "floor": floor, "state": f"turn {turn}  HP {hp}/80 block 0  energy 3/3  hand [Strike(1)]  "
            f"enemies [{enemies}]", "plan": plan}


RECORDS = [
    {"kind": "combat", "state": "turn 3  HP 70/80 block 0  energy 3/3  hand []  enemies [1/9 intent 0]", "plan": ""},
    {"kind": "game_over", "floor": 2, "hp": 0, "won": False},  # an older run
    {"kind": "new_run", "ascension": "1"},
    {"kind": "neow", "pick": "Lava Rock"},
    combat(1, 80, "20/20 intent 6", "Defend, end turn (deal 0, kill 0, take 0 of 6)", 1),
    {"kind": "llm_fight", "choice": "Defend", "reason": "block", "source": "llm", "enemies": ["Shrinker Beetle"]},
    combat(2, 78, "20/20 intent 6", "Strike -> enemy 1, end turn (deal 6, kill 0, take 6 of 6)", 1),
    {"kind": "card_choice", "floor": 2, "offers": [{"name": "Body Slam"}, {"name": "Twin Strike"}], "pick": "Body Slam",
     "why": "llm: take Body Slam (Barricade)"},
    {"kind": "llm_pick", "pick": "Body Slam", "build": "Barricade", "committed_at": 5},
    {"kind": "campfire", "hp": 40, "max_hp": 80, "pick": "rest"},
    combat(1, 40, "53/53 Strength 3 intent 12", "Defend, end turn (deal 0, kill 0, take 2 of 12)", 6),
    {"kind": "llm_fight", "choice": "Defend", "reason": "block", "source": "simulator", "enemies": ["Byrdpip"]},
    combat(2, 38, "40/53 Strength 9 intent 18", "Strike -> enemy 1, end turn (deal 6, kill 0, take 18 of 18)", 6),
    combat(3, 20, "34/53 Strength 15 intent 24", "End turn (deal 0, kill 0, take 14 of 24)", 6),
    {"kind": "game_over", "floor": 6, "hp": 0, "won": False},
    {"kind": "game_over", "floor": 6, "hp": 0, "won": False},  # the screen is logged on every look
]

run = review.last_run(RECORDS)
check("the last run starts at its new_run record", run[0]["kind"], "new_run")
check("the last run ends at its game over", run[-1]["kind"], "game_over")
fights = review.split_fights(run)
check("two fights found", len(fights), 2)
busy = [combat(1, 80, "20/20 intent 6", ""), {"kind": "turn_over"}, {"kind": "a kind of record added later"}, combat(2, 78, "14/20 intent 6", ""),
        {"kind": "look_again"}, combat(1, 78, "30/30 intent 9", ""), {"kind": "remove", "card": "Strike"}, combat(2, 70, "9/9 intent 3", "")]
check("what is logged in a fight does not split it, a new turn 1 does", [len(review._turns(f)) for f in review.split_fights(busy)], [2, 1, 1])
check("removed cards are in the story's head", review.run_story(busy).splitlines()[1], "Cards removed: Strike")
longer = [r for n in range(1, 41) for r in (
    {"kind": "map", "choice": f"room {n}", "why": "w" * 90}, combat(1, 80, "20/20 intent 6", "", n),
    {"kind": "card_choice", "floor": n, "offers": [{"name": "Body Slam"}], "pick": "Body Slam", "why": "because " * 20})]
told = review.run_story(longer)
check("a long run keeps every fight, without the map", (len(told) <= review.STORY_CHARS, "left out" in told, "Map:" in told,
      all(f"(floor {n})" in told for n in range(1, 41))), (True, False, False, True))
check("a fight made shorter keeps its potions and losses, the last one everything",
      [review.shortened(x, 3) for x in ("Fight 1: A.\n  enemies at the last decision: 5/9\n  turn 2: lost 9 HP. Last plan: Strike\n"
                                        "  potions: Fire Potion (kills (now)); Ashwater (junk)", "Fight 2: B.\n  DIED here. Last plan: Strike")],
      ["Fight 1: A.\n  turn 2: lost 9 HP.\n  potions: Fire Potion; Ashwater", "Fight 2: B.\n  DIED here. Last plan: Strike"])
check("enemy names come from the LLM records", fights[0].names, ["Shrinker Beetle"])

story = review.run_story(run, ["Strike", "Body Slam"], "")
bath = {"kind": "event", "title": "Abyssal Baths", "pick": "Linger", "options": ["Linger: Gain 2 Max HP. Take 14 damage."]}
wet = review.run_story([*run[:-2], bath, {"kind": "game_over", "floor": 6, "hp": 0, "won": False}], ["Strike"], "")
check("run 12: the event killed, not the fight before", ("DIED here, in this event" in wet, wet.count("DIED here")), (True, 1))
check("an event long before the end did not", review.event_death([bath, *run]), None)
check("the story says how it ended", story.startswith("Result: DIED on floor 6, ascension 1"), True)
check("the story names the committed build", "Barricade (committed on floor 5)" in story, True)
check("HP lost per enemy turn is listed", "HP lost each enemy turn: 2, 18, 20" in story, True)
check("a turn worse than predicted is called out", "turn 3: lost 20 HP" in story, True)
check("the scaling enemy shows at the end", "Strength 15" in story, True)
check("the death is marked", "DIED here" in story, True)
check("card picks with reasons", "took Body Slam" in story, True)
late = [combat(1, 80, "20/20 intent 6", "")] + [{"kind": "llm_fight", "source": "simulator", "error": e} for e in
                                                ("no answer: took too long", "not JSON: Expecting value", "")]
check("a late answer is not told as an illegal play", [x.strip().split(";")[0] for x in review.run_story(late).splitlines() if "LLM" in x],
      ["the LLM's answer took too long or did not come 2 time(s)", "the LLM gave no legal play 1 time(s)"])
check("simulator fallbacks are counted", "simulator played instead" in story, True)

tmp = Path(tempfile.mkdtemp())
review.LESSONS_FILE, review.RULES_DIR = tmp / "what_i_learned.md", tmp / "learned_rules"
review.OLD_RULES_FILE = tmp / "learned_rules.md"
review.OLD_RULES_FILE.write_text("# Old\n\n- An old rule\n", encoding="utf-8")
check("the old single list is the general one until it is sorted", review.learned_rules("Barricade"), ["An old rule"])
review.load_records = lambda days=2: RECORDS

answers = []
real_ask = llm.ask


def fake_ask(system, user, model=None, kind="", options=None, careful=False):
    llm.last.update(seconds=0.0, error="", raw="")
    return answers.pop(0) if answers else None


llm.ask = fake_ask
answers[:] = [{"summary": "Died to a scaling enemy — too slow.", "mistakes": ["Blocked while Byrdpip scaled"],
               "what_worked": ["Body Slam pick"], "lessons": ["Kill Strength-scaling enemies fast"]},
              {"general": ["Kill Strength-scaling enemies fast"], "build": ["Upgrade Body Slam first"]}]
check("review writes lessons", review.review_last_run(["Strike"], "Barricade", False, say=lambda m: None), True)
text = review.LESSONS_FILE.read_text(encoding="utf-8")
check("lessons file has the run heading", "died on floor 6, Barricade" in text, True)
check("lessons file has the mistakes", "- Blocked while Byrdpip scaled" in text, True)
check("no em dashes written", "—" in text, False)
check("the general rule is in the general list", review.learned_rules(), ["Kill Strength-scaling enemies fast"])
check("the build's own rule comes first for that build", review.learned_rules("Barricade"),
      ["Upgrade Body Slam first", "Kill Strength-scaling enemies fast"])
check("another build does not get it", review.learned_rules("Strength"), ["Kill Strength-scaling enemies fast"])

answers[:] = [{"summary": "Won.", "lessons": ["Barricade with Body Slam works"]}, None]
review.review_last_run([], "", True, say=lambda m: None)
check("a second run is appended", review.LESSONS_FILE.read_text(encoding="utf-8").count("## "), 2)
check("no rules answer: the rules stay, and an unweighed lesson is no rule", review.stored_rules("Barricade"), ["Upgrade Body Slam first"])
check("but it is in the lessons file", "Barricade with Body Slam works" in review.LESSONS_FILE.read_text(encoding="utf-8"), True)
answers[:] = [{"general": [], "build": ["Only this"]}]
check("an empty list in the answer keeps the old one", review.update_rules(["x"], "Barricade"),
      {None: ["Kill Strength-scaling enemies fast"], "Barricade": ["Upgrade Body Slam first", "Only this"]})
answers[:] = [{"general": ["G"], "build": ["Not for this run"]}]
check("a run without a build changes only the general list", review.update_rules(["x"]), {None: ["Kill Strength-scaling enemies fast", "G"]})
answers[:] = [{"general": ["G", "Never use a potion only to free a slot"], "build": []}]
check("lessons on potions never become rules: the user set those", review.update_rules(["x"]), {None: ["Kill Strength-scaling enemies fast", "G"]})
check("only potion lessons: the lists stay", review.update_rules(["Save potions for bosses"]), {None: review.stored_rules()})
check("a flexible run without a commitment has no build", review.run_build([], "flexible"), None)

answers[:] = [None]
check("no answer from the model: nothing written", review.review_last_run([], "", False, say=lambda m: None), False)

c = Combat(40, 80, 0, 1, 3, 3, [Card("Strike", 1, 0.4, 0.82)], [Enemy(30, 40, 0.65, 0.7, 13, 1)])
brain.learned_rules = review.learned_rules
check("general rules go into the fight prompt", "Kill Strength-scaling enemies fast" in brain.fight_prompt(c, [], [], []),
      True)
check("a build's rules wait for the commitment", "Upgrade Body Slam first" in brain.fight_prompt(c, [], [], []), False)
check("then they go in, where they fit", ["Upgrade Body Slam first" in review.learned_rules("Barricade", about)
                                         for about in ("campfire", "fight")], [True, False])
check("a rule about one enemy is only for its fights",
      [review.fits("Mecha Knight: block big on its attack turns", "fight", e) for e in (["Mecha Knight"], ["Nibbit"])],
      [True, not cx.available()])
check("rules before and after committing", [brain.rules_for("Barricade", f)[0] for f in (None, 6)],
      ["Kill Strength-scaling enemies fast", "Upgrade Body Slam first"])
review.write_rules([f"g{i}" for i in range(20)])
review.write_rules([f"b{i}" for i in range(20)], "Barricade")
fed = review.learned_rules("Barricade")
check("a prompt gets 15 rules: 10 of the build, then 5 general", (len(fed), fed[9], fed[10]), (15, "b9", "g0"))
check("15 general rules without a build", len(review.learned_rules()), 15)
review.write_rules(["b0"], "Barricade")
check("general rules fill the places a build leaves", len(review.learned_rules("Barricade")), 15)

llm.ask = real_ask
if "--live" in sys.argv:
    ok = review.review_last_run(["Strike", "Body Slam"], "Barricade", False)
    check("live review writes lessons", ok, True)
    print(review.LESSONS_FILE.read_text(encoding="utf-8")[-1500:])

old = [f"r{i}" for i in range(15)]
check("a full list: two new rules, the least important left out make room",
      review.slowly(old, ["n1", "n2", "n3", "r14"], 15), [*old[:12], "r14", "n1", "n2"])
check("with room nothing goes", review.slowly(["gap rule", "b"], ["n", "b"], 15), ["gap rule", "b", "n"])
review.write_rules(["x1"], "Barricade")
review.write_rules(["x2"], "Barricade")
check("the rules before are kept in a copy", any("x1" in p.read_text() for p in (review.rules_file("Barricade").parent / "before").glob("*.md")), True)

OLD = "After committing, upgrade Strikes and the Strike-scaling payoffs (Perfected Strike, Twin Strike) before utility cards like Pillage."
NEW = "After committing, upgrade Strikes and the Strike-scaling payoffs (Perfected Strike, Twin Strike, Setup Strike) before utility cards like Pillage or Taunt."
OTHER = "Take Strength powers like Inflame that scale Strike damage, and never let an event remove one."
check("a rule that nearly repeats one takes no second place", review.slowly([OLD], [NEW, OTHER], 10), [OLD, OTHER])
check("two on one subject are not the same", review.same_rule("Keep the deck at 15-20 cards: remove curses, then Strikes, then Defends.",
      "Removal order: curses, then Strikes, then Defends; once committed remove at every opportunity."), False)

def at(turn, floor=33):
    return {"kind": "combat", "floor": floor, "plan": "", "state": f"turn {turn}  HP 50/80 block 0  energy 3/3  hand []  enemies [9/9 intent 9]"}


EVENT = {"kind": "event", "title": "Sandpit", "options": ["280/321: 4 4"]}
check("a card read as an event does not split a fight; a real event, another floor or a new first turn does",
      [len(review.split_fights(x)) for x in ([at(1), EVENT, EVENT, at(2)], [at(3), EVENT, at(1)], [at(1), EVENT, at(2, 34)],
                                             [at(1), {"kind": "card_choice"}, at(2)])], [1, 2, 2, 2])
card, cx.card = cx.card, lambda n: {"name": n, "text": "Gain 5 Block." if n == "Defend" else "Deal 6 damage."}


def ends(energy, hand, after, plan="End turn (deal 0, kill 0, take 9 of 9)"):
    f = review.split_fights([{"kind": "combat", "floor": 3, "plan": plan, "state": f"turn 1  HP 50/80 block 0  energy {energy}/3  hand [{hand}]  enemies [9/9 intent 9]"},
                             {"kind": "combat", "floor": 3, "plan": "", "state": f"turn 2  HP {after}/80 block 0  energy 3/3  hand []  enemies [9/9 intent 9]"}])[0]
    return len(review.unspent(f, review._turns(f), None))


check("unspent energy: with a block card and HP lost, and not without one of them",
      [ends(1, "Defend(1)", 41), ends(0, "Defend(1)", 41), ends(1, "Defend(2)", 41), ends(1, "Defend(None)", 41), ends(1, "Strike(1)", 41),
       ends(1, "Defend(1)", 47), ends(1, "Defend(1)", 41, "Defend, end turn (take 4 of 9)")], [1, 0, 0, 0, 0, 0, 0])
cx.card = card

print(f"test_review: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
