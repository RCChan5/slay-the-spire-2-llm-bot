"""Switches for the additions of 2026-12-22, so that each can be compared with and without (tools/ideasbench.py).

"winrates" replaces the card tiers (one website's opinion) by what taking a card did for real players: runs won when it was
taken against runs won when it was offered and skipped. The tiers hardly agree with that (rank correlation 0.06 over 70
cards). It needs context/ironclad_pick_rates.json. Off until Qwen4 was tested with it (tools/pickreplay.py).

"buildtiers": once the run has committed to a build, card picks and shops go by that build's own card tiers instead
(context/ironclad_build_tiers.json); before that nothing changes. Off until Qwen4 was tested with it (tools/pickreplay.py).

Two more are off, because they did not make Qwen4's answers better there: the boss in the prompts (card picks 9.36 worse than
the best answer with it, 8.67 without) and the choice of the upgrade (4.81 against 4.71 for the fixed order).
"ahead" (two reads of the same picture at once, ahead.py) is off until its speed and memory are measured on the Mac
(python -m tools.speedcheck --ahead).
The environment variables STSBOT_OFF and STSBOT_ON switch by name, for example STSBOT_OFF=lookahead STSBOT_ON=boss."""

from __future__ import annotations

import os

NAMES = ("patterns", "lookahead", "boss", "rules", "campfire", "relics", "winrates", "buildtiers", "ahead")
DEFAULT_OFF = {"boss", "campfire", "winrates", "buildtiers", "ahead"}


def _named(var: str) -> set[str]:
    return {n.strip() for n in os.environ.get(var, "").split(",") if n.strip()}


off: set[str] = (DEFAULT_OFF - _named("STSBOT_ON")) | _named("STSBOT_OFF")


def on(name: str) -> bool:
    return name not in off
