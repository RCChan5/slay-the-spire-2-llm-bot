"""Switches for the additions of 2026-12-22, so that each can be compared with and without (tools/ideasbench.py).

"winrates" (real players' win rates in the card question) is off until the user decides: it can pull picks away from their
card guide (tools/pickreplay.py shows how often). Two more are off, because they did not make Qwen4's answers better there: the boss in the prompts (card picks 9.36 worse than
the best answer with it, 8.67 without) and the choice of the upgrade (4.81 against 4.71 for the fixed order).
"ahead" (two reads of the same picture at once, ahead.py) is off until its speed and memory are measured on the Mac
(python -m tools.speedcheck --ahead).
"digits" (the digit matcher reads along and is compared, shadow.py) changes nothing the bot does; it is for measuring.
"readers" (one model reads several groups of crops at once, ocr.py) is off until the Mac shows what it gains
(python -m tools.speedcheck --readers).
"trust" (no question to Qwen4 where the simulator's first plan is clearly the best, brain.simulator_sure) is off until
tools/ideasbench.py and the logs (python -m tools.thinkreport --agree) show that nothing is lost.
The environment variables STSBOT_OFF and STSBOT_ON switch by name, for example STSBOT_OFF=lookahead STSBOT_ON=boss."""

from __future__ import annotations

import os

NAMES = ("patterns", "lookahead", "boss", "rules", "campfire", "relics", "winrates", "ahead", "digits", "readers", "trust")
DEFAULT_OFF = {"boss", "campfire", "winrates", "ahead", "digits", "readers", "trust"}


def _named(var: str) -> set[str]:
    return {n.strip() for n in os.environ.get(var, "").split(",") if n.strip()}


off: set[str] = (DEFAULT_OFF - _named("STSBOT_ON")) | _named("STSBOT_OFF")


def on(name: str) -> bool:
    return name not in off
