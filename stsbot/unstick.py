"""When the bot is stuck: the local vision LLM looks at the screen and picks what to press (user's request,
2026-11-13). Every attempt is logged to logs/unstuck.jsonl with its screenshot in shots/, for later fixes.

The model gets the screenshot and a numbered list of things to press: every text on screen (buttons are text)
and the game's usual buttons. It answers with one number. Anything that could end the run (abandon, quit,
the main menu) is never offered.
"""

from __future__ import annotations

import base64
import json
import re
import time
from pathlib import Path

import cv2

from . import llm

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "logs" / "unstuck.jsonl"
NEVER = re.compile(r"abandon|quit|exit|main menu|delete|settings|give up|forfeit", re.I)
VISION_MODEL = "qwen3-vl:8b-instruct"  # looks at the screenshot when the selected model cannot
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
(its name), not End Turn or Skip: the game waits for the choice. Do not choose anything that would end or
abandon the run.

Reply with JSON only: {"choice": <number from the list>, "reason": "<one short sentence>"}."""


def candidates(lines, W: int, H: int) -> list[tuple[str, tuple[float, float] | str]]:
    out: list[tuple[str, tuple[float, float] | str]] = []
    for l in lines:
        t = l.text.strip()
        fy = l.center[1] / H
        if len(t) < 2 or fy < 0.07 or NEVER.search(t):  # the top bar holds HP, gold and the clock
            continue
        out.append((f"text '{t}' at ({l.center[0] / W:.2f}, {fy:.2f})", (l.center[0] / W, fy)))
    out += [(name, point) for name, point in BUTTONS]
    out.append(("press Escape (close a window or menu)", "esc"))
    return out[:60]


def pick_model() -> tuple[str | None, str]:
    """(the model to show the screenshot to, ""): the selected one if it can read pictures, else VISION_MODEL.
    (None, what to do about it) if that one is not installed."""
    try:
        if "vision" in (llm.capabilities(llm.MODEL) or ()):
            return llm.MODEL, ""
        if llm.capabilities(VISION_MODEL) is None:
            return None, (f"{llm.MODEL} cannot read pictures or is not installed, and {VISION_MODEL} is not "
                          f"installed in Ollama; run: ollama pull {VISION_MODEL}")
    except (OSError, ValueError):
        pass  # Ollama does not answer properly: the call itself reports that
    return VISION_MODEL, ""


def ask(img, lines, why: str, tried: list[str]) -> tuple[tuple[float, float] | str | None, str, str]:
    """(what to press, its description, the model's reason); None if the model gave no usable answer."""
    model, problem = pick_model()
    if model is None:
        return None, "", problem
    H, W = img.shape[:2]
    cands = candidates(lines, W, H)
    small = cv2.resize(img, (1280, 720))
    ok, buf = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    pic = base64.b64encode(buf.tobytes()).decode() if ok else None
    user = (f"Why it seems stuck: {why}\n"
            + (f"Already tried without effect: {'; '.join(tried)}\n" if tried else "")
            + "\nThings it can press:\n" + "\n".join(f"{k}. {d}" for k, (d, _) in enumerate(cands, 1)))
    ans = llm.ask(SYSTEM, user, model=model, kind="unstick", images=[pic] if pic else None,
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
