"""Potion rules on made-up belts (run: python -m tests.test_potions)."""

import sys

from stsbot.potions import (choose_potion, from_tooltip, general_worth, make_potion, slot_count, spend_reason,
                            weakest_to_replace)

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


bomb = from_tooltip(0, "Explosive Ampoule Deal 10 damage to ALL enemies.")
memory = from_tooltip(1, "Liquid Memories Choose a card in your Discard Pile and return it to your Hand.")
guard = from_tooltip(2, "Block Potion Gain 12 Block.")
fire = from_tooltip(1, "Fire Potion Deal 20 damage.")

check("name and effect split", (bomb.name, bomb.effects.damage, bomb.effects.all_enemies),
      ("Explosive Ampoule", 10, True))
check("A4 has two slots", (slot_count(3), slot_count(4)), (3, 2))
check("normal fight, room on the belt: keep potions", spend_reason("normal", 2, 3, 10, 40), "")
check("full belt: spend in any fight", spend_reason("normal", 3, 3, 0, 40), "full")
check("A4 full at two", spend_reason("normal", 2, 2, 0, 60), "full")
check("elite and boss: spend", (spend_reason("elite", 1, 3, 0, 60), spend_reason("boss", 1, 3, 0, 60)), ("elite", "boss"))
check("a deadly hit is an emergency anywhere", spend_reason("normal", 1, 3, 20, 20), "emergency")
check("an empty belt is never a question", [spend_reason(k, 0, 3, 99, 5) for k in ("normal", "elite", "boss")], [""] * 3)

check("no reason: no potion", choose_potion([bomb, memory], "", 12, 0, 40, 80, [30]).potion, None)
check("full belt: use one", choose_potion([bomb, memory, guard], "full", 12, 0, 40, 80, [30]).potion is not None, True)
check("full belt: never the one it cannot judge",
      choose_potion([memory, guard, bomb], "full", 0, 0, 70, 80, [30]).potion.name != "Liquid Memories", True)
check("emergency with room: finish the enemy", choose_potion([bomb, memory], "emergency", 20, 0, 17, 80, [5]).potion.name,
      "Explosive Ampoule")
check("emergency: block when nothing can kill",
      choose_potion([memory, guard], "emergency", 20, 5, 10, 80, [30]).potion.name, "Block Potion")
ch = choose_potion([fire, guard, bomb], "full", 0, 0, 70, 80, [30, 8])
check("single-target potion aims at the weakest enemy", (ch.potion.name, ch.target), ("Fire Potion", 1))
power = make_potion(0, "Power Potion", "Choose 1of 3random Power cards to add into your Hand. It's free to play this turn.")
check("a full belt of card-choice potions empties too", choose_potion([power], "full", 0, 0, 60, 80, [30]).potion, power)
fairy = make_potion(1, "Fairy in a Bottle", "When you would die, heal to 30% of your Max HP instead.")
check("a potion that works by itself is never drunk", (fairy.usable, choose_potion([fairy], "boss", 30, 0, 9, 80, [30]).potion),
      (False, None))
poison = make_potion(0, "Poison Potion", "Apply 6 Poison.")
check("needs a target: unknown debuffs too, not ALL", (poison.needs_target, fire.needs_target, bomb.needs_target,
                                                     guard.needs_target), (True, True, False, False))
check("better reward: throw out the weakest", weakest_to_replace(fire, [guard, make_potion(1, "Swift Potion", "Draw 3 cards.")]), 1)
check("no better reward: keep the belt", weakest_to_replace(make_potion(0, "Swift Potion", "Draw 3 cards."), [fire, bomb]), None)
check("one the rules cannot judge is not swapped in", (general_worth(memory), weakest_to_replace(memory, [fire])), (None, None))
check("the name stops before 'Exhaust your Hand'", from_tooltip(0, "Glowwater Potion Exhaust your Hand. Draw 10 cards.").name,
      "Glowwater Potion")

print(f"test_potions: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
