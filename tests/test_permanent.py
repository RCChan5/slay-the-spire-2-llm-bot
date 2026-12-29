"""Learned rules that become permanent, with a stand-in for the model: python -m tests.test_permanent"""
import json
import sys
import tempfile
from pathlib import Path

from stsbot import ideas, llm, permanent, review, runlog

passed = failed = 0


def check(name, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {name}\n  got  {got}\n  want {want}")


tmp = Path(tempfile.mkdtemp())
review.LESSONS_FILE, review.RULES_DIR, review.OLD_RULES_FILE = tmp / "l.md", tmp / "learned_rules", tmp / "none.md"
runlog.RUNS_FILE = tmp / "runs.jsonl"
answers, asked = [], []
STORY = "Result: DIED\nFight 1: A."
real_problem, permanent.guide_problem = permanent.guide_problem, lambda rule, build=None: ""  # tested on its own below


def fake_ask(system, user, *a, kind="", **k):
    asked.append((kind, user))
    llm.last.update(seconds=0.0, error="", raw="")
    return answers.pop(0) if answers else None


real_ask, llm.ask = llm.ask, fake_ask


def floors(*pairs):
    runlog.RUNS_FILE.write_text("".join(json.dumps({"t": t, "floor": f, "build": b}) + "\n" for t, f, b in pairs), encoding="utf-8")


def one_run(n, answer, old=None, new=None):
    """A finished run with one lesson: counted, then written."""
    old = old or {None: review.stored_rules()}
    answers[:] = [answer and {**answer, "backed": [{"rule": n, "line": 1} for n in answer["backed"]]}]
    fixed, notes = permanent.after_run(f"2027-01-{n:02}", ["a lesson"], old, new or old, STORY)
    for b, kept in (new or old).items():
        review.write_rules(kept, b, fixed[b])
    return [x.split(":")[0] for x in notes]


review.write_rules(["A", "B", "C"])
check("no headings while nothing is permanent", "##" in review.rules_file().read_text(encoding="utf-8"), False)
got = [one_run(n, {"backed": [2, 3], "against": []}) for n in (1, 2, 3)]
check("three runs are not enough", (got, permanent.rules()), ([[], [], []], []))
check("a second review of one run does not count again", (one_run(3, {"backed": [2, 3], "against": []}), permanent.rules()), ([], []))
check("the fourth run: one rule at a time", (one_run(4, {"backed": [2, 3], "against": []}), permanent.rules()), (["Permanent now"], ["B"]))
check("the next one a run later", (one_run(5, None), permanent.rules()), (["Permanent now"], ["B", "C"]))
check("permanent ones come first and all are still read", review.stored_rules(), ["B", "C", "A"])
check("the files say which", "## Permanent\n\n- B\n- C\n\n## On trial\n\n- A\n" in review.rules_file().read_text(encoding="utf-8"), True)

answers[:] = [{"general": ["B in other words", "D"], "build": []}]
asked.clear()
new = review.update_rules(["x"])
check("a rewrite can't drop or reword them", new[None][:2], ["B", "C"])
check("the LLM is told which stay", "Permanent rules (they stay as they are):\n- B\n- C" in asked[0][1], True)
review.write_rules([f"p{i}" for i in range(8)] + [f"t{i}" for i in range(7)], None, [f"p{i}" for i in range(8)])
answers[:] = [{"general": [f"n{i}" for i in range(15)], "build": []}]
new = review.update_rules(["x"])[None]
check("a full list keeps its size, its permanent rules and the slow change", (len(new), new[:8], new[8:10], new[10:]),
      (15, [f"p{i}" for i in range(8)], ["t0", "t1"], ["t2", "t3", "t4", "n0", "n1"]))
review.write_rules(["S"], "Strength", ["S"])
answers[:] = [{"general": [], "build": ["Other"]}]
check("the same for a build", review.update_rules(["x"], "Strength")["Strength"], ["S", "Other"])

# against
review.write_rules(["B", "C", "A"], None, ["B", "C"])
permanent._save({"general": {"B": {"since": "2027-01-01", "backed": ["2027-01-01"] * 4, "against": []}}})
check("two runs against it are not enough", ([one_run(n, {"backed": [], "against": [1]}) for n in (6, 7)], "B" in permanent.rules()), ([[], []], True))
check("three are", (one_run(8, {"backed": [], "against": [1]}), permanent.rules(), "B" in review.stored_rules()), (["On trial again"], ["C"], True))
check("backed as often meanwhile, it stays", permanent.refuted({"backed": ["2", "4", "6"], "against": ["1", "3", "5"]}), False)
check("a mixed record is not enough", permanent.earned("X", {"since": "2027", "backed": list("12345"), "against": list("67")}), False)

# what repetition alone would get wrong
e = {"since": "2027-01-10", "backed": list("123456"), "against": []}
from stsbot import context as cx
real_guide, cx.overview_text = cx.overview_text, lambda: "Act 1 needs, in this order: damage, AoE, Block."
asked.clear()
check("early commitment and another HP to rest at are refused without a question",
      ([bool(real_problem(r)) for r in ("Commit to one build by floor 3-4 and skip the rest.", "Commit to a build early.",
                                        "Smith by default at campfires; rest only when HP is under about 40%.")], asked), ([True] * 3, []))
answers[:] = [{"fits": True}, {"fits": False, "why": "AoE comes first"}, {"fits": "yes"}, None]
check("the others are held against the guide; no clear answer is no yes",
      [real_problem(r) for r in ("Rest below 75% HP.", "Block before AoE.", "X", "X")], ["", "AoE comes first", None, None])
check("the LLM gets the guide and the player's own rules", ("in this order: damage" in asked[0][1], "rest below 75%" in asked[0][1]), (True, True))
cx.overview_text = lambda: ""
check("without the guides none can be checked", real_problem("X"), None)
cx.overview_text = real_guide
review.write_rules(["R", "Q"], None, [])
full = {"since": "2027-01-01", "backed": list("1234"), "against": []}
for name, verdict, want, note in (("no answer: it waits", None, [], []), ("a rule against the guide is not made permanent", "why", [], ["Not permanent"]),
                                  ("nor asked about again", "", [], [])):
    if verdict != "":
        permanent._save({"general": {"R": dict(full)}})
    permanent.guide_problem = lambda rule, build=None, v=verdict: v
    check(name, (one_run(20, None), permanent.rules()), (note, want))
permanent.guide_problem = lambda rule, build=None: ""
floors(*[(f"2027-01-0{i}", 33, "Strength") for i in range(1, 6)], *[(f"2027-01-1{i}", 17, "Strength") for i in range(1, 4)])
check("three runs since it say nothing yet", permanent.earned("Never spread picks.", e), True)
floors(*[(f"2027-01-0{i}", 33, "Strength") for i in range(1, 6)], *[(f"2027-01-1{i}", 17, "Strength") for i in range(1, 5)])
check("runs end earlier since it was written: not permanent", permanent.earned("Never spread picks.", e), False)
check("another build's runs do not count for a build", permanent.earned("X", e, "Exhaust"), True)
runlog.RUNS_FILE.unlink()

# an odd answer
answers[:] = [{"backed": [0, 9, "1", True, 2, {"rule": 9, "line": 1}, {"rule": 2, "line": 1}], "against": [2, 1]}]
check("numbers out of range, and one in both lists", permanent.judge(["a", "b"], ["x"], STORY), (set(), {"a"}))
check("no lessons: no question", (permanent.judge(["a"], [], STORY), answers), ((set(), set()), []))
answers[:] = [{"backed": [{"rule": 1, "line": 2}, {"rule": 2, "line": 3}, {"rule": 3}, 4]}]
check("a vote needs a line of the story", permanent.judge(list("abcd"), ["x"], STORY), ({"a"}, set()))
WASTE = "Never end a turn with unspent energy when a hit is coming."
yes = {"backed": [{"rule": 1, "line": 1}]}
answers[:] = [yes, yes]
check("unspent energy counts only when the log shows it",
      [permanent.judge([WASTE], ["x"], t)[0] for t in (STORY, STORY + "\n  turn 5: ended with 1 energy unspent and Defend in hand, then lost 9 HP")],
      [set(), {WASTE}])

# by hand
review.write_rules([f"g{i}" for i in range(15)], None, [])
permanent._save({})
permanent.add({"general": {"g3": ["2026-12-22"], "new one": ["2026-12-23", "2026-12-22"]}})
check("added by hand", (permanent.rules(), len(review.stored_rules()), permanent.evidence()["general"]["new one"]["since"]),
      (["g3", "new one"], 15, "2026-12-22"))
permanent.add({"refused": {"general": {"g5": "the guide says otherwise"}}})
check("refused by hand", (permanent.evidence()["general"]["g5"]["refused"], permanent.rules()), ("the guide says otherwise", ["g3", "new one"]))
permanent.add({"dropped": {"general": ["g5"]}})
check("dropped by hand; the others stay", ("g5" in review.stored_rules(), len(review.stored_rules()), permanent.rules()), (False, 14, ["g3", "new one"]))
asked.clear()
answers[:] = [{"general": ["g0", "g5", "Rest only under 40% HP before a boss.", "fine"], "build": []}]
got = review.update_rules(["x"])[None]
check("a review can't bring back what goes against the player's rules", ([r in got for r in ("g5", "Rest only under 40% HP before a boss.", "fine")],
      "never write these, in any words):\n- g5" in asked[0][1]), ([False, False, True], True))
answers[:] = [None]
permanent.after_run("2027-03-01", ["x"], {None: got}, {None: got}, STORY)
check("it stays known after the next run", permanent.refused(), ["g5"])
p = review.rules_file()
p.write_text(p.read_text(encoding="utf-8").replace("- g3\n", ""), encoding="utf-8")
answers[:] = [{"general": ["g0"], "build": []}]
check("a rule the user deletes stays away", "g3" in review.update_rules(["x"])[None], False)
ideas.off.add("permanent")
review.write_rules(review.stored_rules())
check("switched off: none, but the file still says which", (permanent.rules(), permanent.marked()), ([], ["new one"]))
ideas.off.discard("permanent")

# the whole step after a run
RUN = [{"kind": "new_run", "ascension": 0, "t": "2027-02-01T10:00:00"},
       {"kind": "game_over", "floor": 5, "hp": 0, "won": False, "t": "2027-02-01T10:30:00"}]
review.load_records = lambda days=2: RUN
review.write_rules(["Block more.", "Rest."], None, [])
permanent._save({"general": {"Block more.": {"since": "2027-01-01", "backed": ["1", "2", "3"], "against": []}}})
answers[:] = [{"summary": "Died.", "lessons": ["Block earlier."]}, {"general": ["Block more.", "Rest."]}, {"backed": [{"rule": 1, "line": 1}], "against": []}]
review.review_last_run([], "", False, say=lambda m: None)
check("a review makes the rule permanent", permanent.rules(), ["Block more."])
check("and says so", "- Permanent now: Block more. (said again after 4 runs)" in review.LESSONS_FILE.read_text(encoding="utf-8"), True)
check("with the run's start as its name", permanent.evidence()["general"]["Block more."]["backed"][-1], "2027-02-01T10:00:00")

if "--live" in sys.argv:  # does the real model see what a lesson repeats and what it turns around?
    llm.ask = real_ask
    RULES = ["In shops spend gold in Act 1 on the way to the boss; save only if another shop is still ahead in this act.",
             "Smith by default at campfires; rest only when HP is under about 40% before an elite or boss.",
             "Never end a turn with unspent energy when incoming damage exceeds your block.",
             "Lagavulin Matriarch: leave her Asleep while you play Powers and draw.",
             "While flexible, take cards that fill a gap (damage, AoE, Block)."]
    TOLD = """Result: DIED on floor 17. Build: flexible (never committed to a build).
Cards removed: none
Fight 5 (floor 12): Bygone Effigy. HP 60 -> 31 over 5 turn(s).
  HP lost each enemy turn: 0, 0, 23, 6 (the plans predicted 0, 0, 13, 6)
Campfire at HP 70/80: smith
Fight 6 (floor 17): Vantom. HP 80 -> 0 over 9 turn(s).
  turn 5: ended with 2 energy unspent and Defend in hand, then lost 27 HP"""
    LESSONS = ["Keep some gold for the Act 2 shop instead of spending it all in Act 1.",
               "Leave the Lagavulin Matriarch asleep and play Powers first.",
               "Spend leftover energy on Block cards before passing when a big hit is coming.",
               "Never spread picks across Strength, AoE, draw and block, even before a build is chosen."]
    got = permanent.judge(RULES, LESSONS, TOLD)
    check("live: backed and contradicted", got, ({RULES[2]}, {RULES[0], RULES[4]}))
    for rule, build, fits in (("Draft a real Block card before an AoE card in Act 1.", None, False),
                              ("Strip Strikes first, then Defends, as soon as the build commits.", "Strength", False),
                              ("Keep the deck at 15-20 cards by end of Act 1: take at least one removal per act.", None, True),
                              ("Waterfall Giant explodes the turn after it hits 0 HP: keep Block ready.", None, True)):
        why = real_problem(rule, build)
        check(f"live: against the guides? {rule} [{why}]", why == "", fits)

print(f"test_permanent: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
