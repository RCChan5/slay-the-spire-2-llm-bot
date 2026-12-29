"""Switches for the additions of 2026-12-22, so that each can be compared with and without (tools/ideasbench.py).

"winrates" (real players' win rates in the card question) is off until the user decides: it can pull picks away from their
card guide (tools/pickreplay.py shows how often). Two more are off, because they did not make Qwen4's answers better there: the boss in the prompts (card picks 9.36 worse than
the best answer with it, 8.67 without) and the choice of the upgrade (4.81 against 4.71 for the fixed order).
"ahead" (two reads of the same picture at once, ahead.py) is off until its speed and memory are measured on the Mac
(python -m tools.speedcheck --ahead).
"digits" (the digit matcher reads along and is compared, shadow.py) changes nothing the bot does; it is for measuring.
"intents" (no tooltip for an attack number that is exactly what the enemy's order of moves says, and no second look at an enemy
that by its order does not attack) is on: it was right 63 of 63 times in run 23 (python -m tools.intentreport).
"order" (what stays the same in a fight comes first in Qwen4's question, so that Ollama can keep it from the question before)
is off: it saved 0.04 s and the answers were no better (python -m tools.ideasbench --order, 2026-12-23).
"readers" (one model reads several groups of crops at once, ocr.py) is off until the Mac shows what it gains
(python -m tools.speedcheck --readers).
"trust" (no question to Qwen4 where the simulator's first plan is clearly the best, brain.simulator_sure) is off until
tools/ideasbench.py and the logs (python -m tools.thinkreport --agree) show that nothing is lost.
"quickeasy" (fight questions without thinking, except elites, bosses and dangerous turns; brain.quick_fight) is on: on 30 hard fights the
answers took 0.9 s instead of 6.4 and were 0.68 worse than the best instead of 1.91 (tools/ideasbench.py --hard). "quick" (bosses
and dangerous turns too) is off: in five boss fights lost with thinking (2026-12-29) its answers were 0.70 HP a question worse than
the simulator's best turn, in 14 elite fights without thinking 0.19, but act 1 elites cost
32 HP each with quick answers (17 fights) and 20 before (41), so elites are thought about again as well.
"fill" (no card reward is skipped in act 1 while the deck has fewer than 17 cards, draft.too_thin) is on since 2026-12-29.
"livelog" (the records for a program that follows the game live, livelog.py) is on; it changes nothing the bot does.
"permanent" (learned rules that many runs' reviews repeat can no longer be reworded or dropped, permanent.py) is on since
2026-12-29, at the user's wish.
"elitehp" (routes are judged by the HP to expect at the first elite, pathplan.expect) is on since 2026-12-29.
The environment variables STSBOT_OFF and STSBOT_ON switch by name, for example STSBOT_OFF=lookahead STSBOT_ON=boss."""

from __future__ import annotations

import os

NAMES = ("patterns", "lookahead", "boss", "rules", "campfire", "relics", "winrates", "ahead", "digits", "readers", "trust", "intents", "order", "quick", "quickeasy", "fill", "livelog", "permanent", "elitehp")
DEFAULT_OFF = {"boss", "campfire", "winrates", "ahead", "digits", "readers", "trust", "order", "quick"}


def _named(var: str) -> set[str]:
    return {n.strip() for n in os.environ.get(var, "").split(",") if n.strip()}


off: set[str] = (DEFAULT_OFF - _named("STSBOT_ON")) | _named("STSBOT_OFF")


def on(name: str) -> bool:
    return name not in off
