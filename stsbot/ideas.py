"""Switches for the additions of 2026-12-22, so that each can be compared with and without (tools/ideasbench.py) and
turned off alone: set the environment variable STSBOT_OFF to their names, for example STSBOT_OFF=lookahead,boss."""

from __future__ import annotations

import os

NAMES = ("patterns", "lookahead", "boss", "rules", "campfire")
off: set[str] = {n.strip() for n in os.environ.get("STSBOT_OFF", "").split(",") if n.strip()}


def on(name: str) -> bool:
    return name not in off
