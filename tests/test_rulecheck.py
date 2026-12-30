"""The check of learned rules against facts, with a small made-up context and log (python -m tests.test_rulecheck).
With --live the real local model corrects two wrong statements (nothing is written outside a temporary folder)."""

import json
import sys
import tempfile
from pathlib import Path

from stsbot import context as cx
from stsbot import llm, review, rulecheck

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


tmp = Path(tempfile.mkdtemp())
(tmp / "builds").mkdir()
(tmp / "sts2_cards.json").write_text(json.dumps({"cards": [
    {"id": n, "name": n, "type": t, "text": x} for n, t, x in (
        ("Bludgeon", "attack", "Deal 32 damage."), ("Colossus", "skill", "Gain 5 Block.\nTake less damage."),
        ("Whirlwind", "attack", "Deal 5 damage to ALL enemies X times."), ("Inflame", "power", "Gain 2 Strength."),
        ("Rupture", "power", "Whenever you lose HP, gain 1 Strength."))]}), encoding="utf-8")
(tmp / "sts2_monsters.json").write_text(json.dumps({"monsters": [
    {"name": "Waterfall Giant", "type": "boss", "special_mechanics": ["Scales in co-op", "Can explode"]}]}), encoding="utf-8")
(tmp / "builds" / "strength.md").write_text("# Strength\n\n## Key cards\n- Inflame\n- Whirlwind\n\n## Good cards\n- Bludgeon\n",
                                            encoding="utf-8")
(tmp / "builds" / "barricade.md").write_text("# Barricade\n\n## Key cards\n- Barricade\n", encoding="utf-8")
cx.CONTEXT, cx.BUILDS_DIR = tmp, tmp / "builds"
for f in (cx._data, cx._card_name_patterns, cx._cards_in):
    f.cache_clear()

CHEESE = {"kind": "event", "title": "Room Full of Cheese", "pick": "Gorge",
          "options": ["Gorge: Choose 2 of 8 random Common cards.", "Search: Lose 14 HP. Obtain the Chosen Cheese."]}
MISREAD = {"kind": "event", "title": "Vulnerable creatures take", "pick": "Gain 5 Block.", "options": ["Gain 5 Block.: Deal 5 damage."]}
facts = rulecheck.facts([CHEESE, MISREAD])
check("a card read as an event is no option", sorted(facts.options), ["Gorge", "Search"])


def wrong(text, build=None):
    return len(rulecheck.problems(text, facts, build))


# the wrong statements the LLM really wrote after a run, then true ones that look alike
check("the free option blamed for the HP cost", wrong("Rest in between and skip the -14 HP Gorge option."), 1)
check("the option that costs it", wrong("Skip the -14 HP Search option before an elite."), 0)
check("run 14: damage at once on an enemy that sleeps", [wrong(t) for t in (
    "Front-load damage on turns 1-3 against Strength-scaling Lagavulin Matriarch.", "Race Waterfall Giant from turn 1.",
    "Leave Lagavulin Matriarch asleep on the first turns.")], [1, 0, 0])
check("another amount", wrong("Search costs 20 HP."), 1)
check("said to be free", wrong("Take Gorge, it has no HP cost."), 0)
check("the cost belongs to another part of the sentence", wrong("Take Gorge, and never lose 14 HP before an elite."), 0)
check("a skill among the attacks", wrong("Take big single-hit or AoE attacks (Bludgeon, Colossus-class) as finishers."), 1)
check("real attacks", wrong("Take big attacks (Bludgeon, Whirlwind)."), 0)
check("block card", (wrong("Take a block card (Colossus)."), wrong("Colossus is a strong block card."), wrong("Bludgeon is a block card.")),
      (0, 0, 1))
check("AoE cards", (wrong("One AoE card (Whirlwind)."), wrong("AoE cards like Bludgeon.")), (0, 1))
check("the nearest word counts", wrong("After attacks, play Powers (Inflame)."), 0)
check("skipping a key card of the build", (wrong("Skip Inflame.", "Strength"), wrong("Never skip Inflame.", "Strength"),
                                           wrong("Skip Inflame until the deck has Block.", "Strength"), wrong("Skip Inflame.", "Barricade")),
      (1, 0, 0, 0))
check("a core card of the wrong build", (wrong("It skipped Rupture on floor 11, which is a core card for Barricade."),
                                         wrong("Inflame is a key card for Strength.")), (1, 0))

ran = rulecheck.Facts(fights=[(15, ["Byrdonis"], [4, 1, 4]), (33, ["The Insatiable"], [33, 20, 13, 20]), (35, ["Devoted Sculptor"], [0, 0]),
                             (40, ["Nibbit"], [12, 12, 12]), (41, ["Nibbit"], [30, 30, 30])])
check("HP a fight cost: only a number that is too low is wrong", [len(rulecheck.problems(t, ran)) for t in (
    "The Insatiable (floor 33) and Devoted Sculptor (floor 35) cost it 0 HP, and floor 15 Byrdonis cost 1.",
    "The Insatiable cost 33 HP.", "The Insatiable cost 20 HP net.", "The Insatiable cost 13 HP on turn 2.", "Nibbit cost 12 HP.",
    "Nibbit on floor 41 cost 12 HP.", "The Insatiable: skip cards that cost 2 energy.")], [1, 0, 0, 0, 0, 1, 0])
check("the fact is given", rulecheck.problems("The Insatiable cost it 0 HP.", ran), ["the fight against The Insatiable on floor 33 cost 33 HP, not 0"])

# how it died
GIANT = [("turn 9  HP 37/80 block 0  energy 0/3  hand []  enemies [10/240 intent 7]", "End turn (take 7 of 7)"),
         ("turn 10  HP 37/80 block 0  energy 1/3  hand [Defend(1)]  enemies []", "End turn (take 0 of 0)"),
         ("turn 11  HP 37/80 block 0  energy 3/3  hand [Defend(1)]  enemies []", "End turn (take 0 of 0)")]
d = rulecheck.death(GIANT, ["Waterfall Giant", "Waterfall Giant"])
check("a boss at 0 HP that still hits is named", ("already fallen to 0 HP" in d.text, "37 HP" in d.lesson, d.enemies),
      (True, True, ["Waterfall Giant"]))
check("one unread screen is not a boss at 0 HP", rulecheck.death(GIANT[:2], ["X"]).lesson, "")
check("enemies with much HP left were only not read",
      rulecheck.death([("turn 3  HP 9/80 block 0  energy 0/3  hand []  enemies [200/240 intent 9]", "")] + GIANT[1:], ["X"]).lesson, "")
d = rulecheck.death([("turn 4  HP 5/80 block 0  energy 0/3  hand []  enemies [22/86 intent 18]", "End turn (take 18 of 18)")], ["X"])
check("a plain death", ("18 damage was incoming" in d.text, d.lesson), (True, ""))

# the whole step, with the review the LLM gave after that run
RUN = [{"kind": "new_run", "ascension": 0}, CHEESE, MISREAD,
       *[{"kind": "combat", "floor": 17, "state": s, "plan": p} for s, p in GIANT],
       {"kind": "llm_fight", "enemies": ["Waterfall Giant", "Waterfall Giant"], "source": "llm"},
       {"kind": "game_over", "floor": 17, "hp": 0, "won": False}]
review.LESSONS_FILE, review.RULES_DIR, review.OLD_RULES_FILE = tmp / "l.md", tmp / "learned_rules", tmp / "none.md"
review.load_records = lambda days=2: RUN
story = review.run_story(review.last_run(RUN), [], "Strength")
check("the story keeps the options apart", "picked Gorge (Choose 2 of 8 random Common cards.). NOT picked: Search (Lose 14 HP." in story, True)
check("the story leaves out the misread event", "Vulnerable creatures" in story, False)
check("the boss is there once", "Waterfall Giant, Waterfall Giant" in story, False)
check("the story says how it died", "How it died (certain" in story, True)

real_ask, asked, answers = llm.ask, [], []


def fake_ask(system, user, *a, kind="", **k):
    asked.append((kind, user))
    return answers.pop(0) if answers else None


llm.ask = fake_ask
MINE = "Skip Inflame."  # wrong by the guide, but it was already there: perhaps the user's own
review.write_rules([MINE], "Strength")
review.write_rules(["Rest under 40% HP."])
answers[:] = [{"summary": "Died.", "mistakes": [], "lessons": ["Skip the -14 HP Gorge option.", "Block more."]},
              {"fixed": ["Skip the -14 HP Search option before an elite."]},
              {"general": ["Rest under 40% HP.", "Skip the -14 HP Gorge option."], "build": [MINE, "Take big attacks (Colossus)."]},
              {"fixed": ["Gorge costs 14 HP: skip it."]}, {"fixed": [""]},   # still wrong, then given up
              {"fixed": ["Attacks (Colossus) are strong."]}, None]           # still wrong, then no answer
review.review_last_run([], "Strength", False, say=lambda m: None)
text = review.LESSONS_FILE.read_text(encoding="utf-8")
lessons = text.split("**Lessons**")[1].split("**Checked")[0]
check("the corrected lesson is kept, the wrong one is not", ("Search option" in lessons, "Gorge" in lessons), (True, False))
check("the LLM is given the fact", "costs no HP" in asked[1][1], True)
check("the missed cause of death is added to the lessons", "still hits after falling to 0 HP" in lessons, True)
check("wrong rules are dropped, the user's stays", review.stored_rules("Strength"), [MINE])
g = review.stored_rules()
check("the cause of death reaches the general rules", (g[0], "Waterfall Giant" in g[1], len(g)), ("Rest under 40% HP.", True, 2))
check("the review says what was done", (text.count("- Corrected: "), text.count("- Dropped: "), text.count("- Added: ")), (1, 2, 1))
asked.clear()
check("nothing wrong: no extra question", (review.checked(["Block more."], facts), asked), ((["Block more."], []), []))
llm.ask = real_ask

if "--live" in sys.argv:
    good, notes = review.checked(["Rest between HP-costing events and skip the -14 HP Gorge option.",
                                  "Once the deck has enough Block, take big single-hit or AoE attacks (Bludgeon, Colossus-class)."],
                                 facts, "Strength")
    print("kept:", *good, "\nnotes:", *notes, sep="\n  ")
    check("live: nothing wrong is left", [p for t in good for p in rulecheck.problems(t, facts, "Strength")], [])

print(f"test_rulecheck: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
