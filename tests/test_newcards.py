"""Cards on offer that the card list does not have (run: python -m tests.test_newcards). Uses a made-up card list."""

import sys
from types import SimpleNamespace

from stsbot import brain, context as cx
from stsbot.draft import Deck, value

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def entry(name, text):
    return {"id": name.lower(), "name": name, "type": "attack", "cost": 1, "cost_upgraded": 1, "text": text, "text_upgraded": text}


real = cx._data
cx._data = lambda: ({cx._norm(c["name"]): c for c in (entry("Glaze", "Draw 1 card."), entry("Slash", "Deal 9 damage."))},
                    {"glaze": "D"}, {}, {}, "")
BLAZE = SimpleNamespace(name="Blaze", cost=1, kind="Attack", text="Deal 12 damage to ALL enemies.\nGain 6 Block.")
SLASH = SimpleNamespace(name="Slash", cost=1, kind="Attack", text="Deal 9 damage.")
UNREAD = SimpleNamespace(name="Outrage", cost=None, kind="", text="")
deck = Deck.starter()
ask = lambda *offers: brain.pick_prompt(list(offers), deck, 3, "flexible", None, True, 60, 80).split("Offered cards:")[-1]

check("new although its name is close to a known one", cx.is_new("Blaze", BLAZE.text), True)
check("a misread name is not new", cx.is_new("Gleze", "Draw 1 card."), False)
check("an upgraded known card is not new", cx.is_new("Glaze+", "anything at all here"), False)
check("Qwen4 gets its text from the screen",
      "- Blaze: cost 1, Attack. Deal 12 damage to ALL enemies. Gain 6 Block. [new card, not rated]" in ask(BLAZE, SLASH), True)
check("and is told how to judge it", brain.NEW_CARD_HINT in ask(BLAZE, SLASH), True)
check("no such hint for known cards", brain.NEW_CARD_HINT in ask(SLASH), False)
check("nothing read but the name", "Outrage: cost not read, ?. (text not read) [new card" in ask(UNREAD), True)
check("the rules value it by its text", value("Blaze", 1, "Attack", BLAZE.text, deck, 12, {})[0] > 5, True)
check("an X cost from the card list", value("Whirlwind", "X", "Attack", "Deal 5 damage to ALL enemies X times.", deck, 12, {})[0] > 0, True)

cx._data = real
print(f"test_newcards: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
