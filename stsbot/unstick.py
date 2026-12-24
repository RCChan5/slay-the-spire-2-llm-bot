"""When the bot is stuck: the local LLM looks at the screen and picks what to press (user's request,
2026-11-13). Every attempt is logged to logs/unstuck.jsonl with its screenshot in shots/, for later fixes.

The model gets the screenshot and a numbered list of things to press: every text on screen (buttons are text)
and the game's usual buttons. It answers with one number. Anything that could end the run (abandon, quit,
the main menu) is never offered.
"""

from __future__ import annotations

import base64
import difflib
import json
import re
import time
from collections import Counter
from pathlib import Path

import cv2

from . import llm

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "unstuck.jsonl"
NEVER = re.compile(r"abandon|quit|exit|main menu|delete|settings|give up|forfeit", re.I)
BUTTONS = [
    ("the check mark (confirm) on the right", (0.954, 0.72)),
    ("Proceed (bottom right)", (0.89, 0.76)),
    ("Skip (bottom middle)", (0.5, 0.85)),
    ("End Turn", (0.892, 0.825)),
    ("the middle of the screen", (0.5, 0.5)),
]

SYSTEM = """You help a bot that plays Slay the Spire 2 through the mouse. It is stuck: the screen has not changed
for a while, or its last clicks did nothing. Look at the screenshot and the list of things it can press, and
choose the one most likely to move the game on (a confirm or proceed button, the choice the screen asks for,
closing an open window). If the screen asks to choose a card ("Choose a card to ..."), press one of the cards
(its name), not End Turn or Skip: the game waits for the choice. Cards that lie open with a check mark beside them are
already chosen: press the check mark. If it asks for several ("Choose 2 cards to ..."),
press different cards one after the other, never one already pressed (that takes it back), then the check mark. Do not choose anything that would end or
abandon the run.

Reply with JSON only: {"choice": <number from the list>, "reason": "<one short sentence>"}."""


def candidates(lines, W: int, H: int, kind: str = "") -> list[tuple[str, tuple[float, float] | str]]:
    out: list[tuple[str, tuple[float, float] | str]] = []
    for l in lines:
        t = l.text.strip()
        fy = l.center[1] / H
        if len(t) < 2 or fy < 0.07 or NEVER.search(t):  # the top bar holds HP, gold and the clock
            continue
        out.append((f"text '{t}' at ({l.center[0] / W:.2f}, {fy:.2f})", (l.center[0] / W, fy)))
    # On the map there is nothing to close: Escape opens the pause menu, where the middle of the screen is next to
    # "Give Up". At an open chest, Skip leaves the relic behind.
    left_out = {"map": ("the middle",), "treasure_open": ("Skip",)}.get(kind, ("-",))
    out = [c for c in out if not (kind == "treasure_open" and "'skip'" in c[0].lower())]
    out += [(name, point) for name, point in BUTTONS if not name.startswith(left_out)]
    if kind != "map":
        out.append(("press Escape (close a window or menu)", "esc"))
    return out[:60]


def alike(a: tuple, b: tuple) -> bool:
    """Whether two reads (kind, texts) show the same screen: small text is read a little differently each time, so that
    an unknown screen looked new at every look, and help came after 90 s instead of 12 (run 25)."""
    if a[0] != b[0] or not a[1] or not b[1]:
        return a == b
    left, same = list(b[1]), 0
    for t in a[1]:
        near = next((x for x in left if x == t), None) or next(iter(difflib.get_close_matches(t, left, 1, 0.7)), None)
        if near is not None:
            left.remove(near)
            same += len(t)
    return same >= 0.85 * max(sum(map(len, a[1])), sum(map(len, b[1])))


def ask(img, lines, why: str, tried: list[str], kind: str = "", before: list[str] = ()) -> tuple[tuple[float, float] | str | None, str, str]:
    """(what to press, its description, the model's reason); None if the model gave no usable answer."""
    if trouble := llm.problem():
        return None, "", trouble
    H, W = img.shape[:2]
    cands = candidates(lines, W, H, kind)
    small = cv2.resize(img, (1280, 720))
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    pic = base64.b64encode(buf.tobytes()).decode() if ok else None
    user = (f"Why it seems stuck: {why}\n"
            + (f"Already pressed, and the screen is still there: {'; '.join(tried)}\n" if tried else "")
            + ("Pressed earlier on this floor; the screen changed, but then the bot was stuck again, so choose another one: "
               + "; ".join(f"{d} ({n} times)" for d, n in Counter(before).items()) + "\n" if before else "")
            + "\nThings it can press:\n" + "\n".join(f"{k}. {d}" for k, (d, _) in enumerate(cands, 1)))
    ans = llm.ask(SYSTEM, user, kind="unstick", images=[pic] if pic else None,
                  options={**llm.OPTIONS, "num_predict": 150})
    if isinstance(ans, dict):
        try:
            k = int(ans.get("choice"))
        except (TypeError, ValueError):
            k = 0
        if 1 <= k <= len(cands):
            return cands[k - 1][1], cands[k - 1][0], str(ans.get("reason", ""))[:200]
    return None, "", llm.last.get("error") or "no usable answer"


def log(record: dict, img=None) -> str:
    LOG.parent.mkdir(exist_ok=True)
    shot = ""
    if img is not None:
        (ROOT / "shots").mkdir(exist_ok=True)
        shot = time.strftime("stuck_%Y%m%d_%H%M%S.png")
        cv2.imwrite(str(ROOT / "shots" / shot), img)
    record = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "shot": shot, **record}
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return shot
