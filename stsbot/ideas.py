"""Switches for the additions of 2026-12-22, so that each can be compared with and without (tools/ideasbench.py).

Two are off, because they did not make Qwen4's answers better there: the boss in the prompts (card picks 9.36 worse than
the best answer with it, 8.67 without) and the choice of the upgrade (4.81 against 4.71 for the fixed order).
The environment variables STSBOT_OFF and STSBOT_ON switch by name, for example STSBOT_OFF=lookahead STSBOT_ON=boss."""

from __future__ import annotations

import os

NAMES = ("patterns", "lookahead", "boss", "rules", "campfire", "relics")
DEFAULT_OFF = {"boss", "campfire"}


def _named(var: str) -> set[str]:
    return {n.strip() for n in os.environ.get(var, "").split(",") if n.strip()}


off: set[str] = (DEFAULT_OFF - _named("STSBOT_ON")) | _named("STSBOT_OFF")


def on(name: str) -> bool:
    return name not in off
