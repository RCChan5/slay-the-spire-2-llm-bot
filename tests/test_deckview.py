"""Deck view page merging on made-up pages (run: python -m tests.test_deckview)."""

import sys

from stsbot.campfire import GridCard, read_grid
from stsbot.deckview import merge_pages
from stsbot.ocr import Line

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def row(names, y):
    return [GridCard(n, "Attack", "", 0.2 + 0.15 * i, y) for i, n in enumerate(names)]


r1 = ["Strike"] * 5
r2 = ["Defend"] * 4 + ["Bash+"]
r3 = ["Shrug It Off", "Ashen Strike", "Cinder"]

# Page 1 shows rows 1 and 2; after scrolling, page 2 shows rows 2 and 3 (row 2 overlaps).
p1 = row(r1, 0.29) + row(r2, 0.64)
p2 = row(r2, 0.25) + row(r3, 0.6)
names = [c.name for c in merge_pages([p1, p2])]
check("overlapping row counted once", names, r1 + r2 + r3)
check("13 cards", len(names), 13)

# No overlap (scrolled a whole page).
check("pages without overlap", [c.name for c in merge_pages([row(r1, 0.3), row(r3, 0.3)])], r1 + r3)

# A single page.
check("one page", len(merge_pages([p1])), 10)

# The real failure: "+" read as "t", one name unreadable (its text read instead), last page read twice.
from stsbot.deckview import clean_name  # noqa: E402

check("Basht -> Bash+", clean_name("Basht"), "Bash+")
check("Shrug It Offt -> Shrug It Off+", clean_name("Shrug It Offt"), "Shrug It Off+")
check("text read as a name", clean_name("Until next turn, prevents"), "Unknown card")
check("a real name stays", clean_name("Ashen Strike"), "Ashen Strike")
check("capitals do not matter", clean_name("Shrug It offt"), "Shrug It Off+")
page1 = row(["Strike"] * 5, 0.3) + row(["Defend"] * 4 + ["Basht"], 0.65)
page2 = row(["Defend", "Defend", "Defend", "Until next turn, prevents", "Basht"], 0.3) +     row(["Shrug It Off+", "Ashen Strike", "Body Slam", "Until next turn, prevents"], 0.65)
page3 = row(["Shrug It Offt", "Ashen Strike", "Body Slam", "Until next turn,prevents"], 0.3)
got = [c.name for c in merge_pages([page1, page2, page3, page3], target=14)]
check("real deck view: 14 cards", len(got), 14)
check("real deck view: names", sorted(set(got)),
      sorted({"Strike", "Defend", "Bash+", "Shrug It Off+", "Ashen Strike", "Body Slam", "Unknown card"}))

check("one card read two ways counts once",
      len(merge_pages([row(["Eastent", "Strike"], 0.3), row(["Fastent", "Strike"], 0.3)])), 2)

# 23 cards (after the deck of 2026-12-29): the second Shrug It Off stands two rows below the first, and one name was covered on one page
deck = ["Strike"] * 3 + ["Defend+", "Defend"] + ["Defend"] * 2 + ["Bash+", "Whirlwind+", "Shrug It Off"] + [
    "Tremble", "Stomp+", "Pillage", "Caltrops", "Inferno"] + ["Pommel Strike", "Demon Form", "Pommel Strike+", "Thrash", "Shrug It Off"] + [
    "Iron Wave", "Exterminate", "Enthralled"]
lines = [deck[i:i + 5] for i in range(0, 23, 5)]
views = [row(lines[i], 0.3) + row(lines[i + 1], 0.65) for i in range(4)]
views[1][2].name = "Until next turn, prevents"
check("the same card in two rows far apart is two cards", [c.name for c in merge_pages(views, 23)], deck)
# Run 4 of 2026-12-29: Large Capsule's Strike stands alone after Bash, and Spoils Map (a "Quest" card) was not taken for a card
lines = [["Strike"] * 5, ["Defend"] * 4 + ["Bash"], ["Strike", "Defend", "Spoils Map", "Headbutt"]]
check("a sixth Strike in another row", [c.name for c in merge_pages([row(lines[0], 0.27) + row(lines[1], 0.62), row(lines[1], 0.39) + row(lines[2], 0.74),
      row(lines[2], 0.63)], 14)], sum(lines, []))
check("a Quest card is a card", [c.name for c in read_grid([Line("Spoils Map", (100, 230, 100, 20), 1.0), Line("Quest", (120, 376, 60, 20), 1.0)], 1000, 1000)],
      ["Spoils Map"])
check("nothing fits the count: as before", len(merge_pages(views, 30)), 23)
check("an upgraded card on a later page keeps its +",
      [c.name for c in merge_pages([row(["Pommel Strike", "Thrash"], 0.3), row(["Pommel Strike+"], 0.3)], 3)],
      ["Pommel Strike", "Thrash", "Pommel Strike+"])

# Run 16: three misread names were tracked as cards of their own.
from stsbot.deckview import KNOWN_NAMES, misread, settle_name  # noqa: E402

KNOWN_NAMES.add("Breakthrough")  # not in the tier list; the card file has it

TRACKED = ["Strike", "Breakthrough", "Blood Wall", "Battle Trance+"]
check("a misread name is the card in the deck", [settle_name(n, TRACKED) for n in (
    "Breakumough", "Bloca Wall", "Battre Trance", "Breakumough+")], ["Breakthrough", "Blood Wall", "Battle Trance", "Breakthrough+"])
check("another real card is itself, also beside a similar one", [settle_name(n, TRACKED) for n in ("Defend", "Bloodletting", "Bash+")],
      ["Defend", "Bloodletting", "Bash+"])
check("which tracked names are misread copies", misread([*TRACKED, "Bloca Wall", "Battre Trance", "Defend"]), ["Bloca Wall", "Battre Trance"])
check("a misread name whose card is not in the deck stays", misread(["Strike", "Bloca Wall"]), [])

from stsbot.bot import offered_name  # noqa: E402

check("a reward's name with the + read as t", [offered_name(n) for n in ("Pommel Striket", "Tremble+", "Headbutt")],
      ["Pommel Strike+", "Tremble+", "Headbutt"])

from stsbot.bot import transformed_cards  # noqa: E402

BOX = "Cards transformed by Pandora's Box."
check("the new cards of Pandora's Box, only by the line at the bottom",
      [transformed_cards([Line(t, (400, y, 200, 20), 1.0)], 1000) for t, y in ((BOX, 955), ("Proceed", 955), (BOX, 290))], [True, False, False])

print(f"test_deckview: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
