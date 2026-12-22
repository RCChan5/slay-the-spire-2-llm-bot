"""Which model the unstick step shows its screenshot to, with a stand-in for Ollama (run: python -m tests.test_unstick)."""

import io
import json
import sys
import tempfile
import urllib.error
from pathlib import Path

import numpy as np

from stsbot import llm, unstick

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


VL = "qwen3-vl:8b-instruct"
CAPS = {  # what Ollama reports for each of the dashboard's choices
    VL: ["completion", "vision", "tools"],
    "qwen3:14b": ["completion", "tools", "thinking"],
    "qwen3.6:35b-a3b-q4_K_M": ["completion", "vision", "tools", "thinking"],
}
WANT = {VL: VL, "qwen3:14b": VL, "qwen3.6:35b-a3b-q4_K_M": "qwen3.6:35b-a3b-q4_K_M"}

installed: set[str] = set()
running = True
chats: list[dict] = []  # the bodies of the /api/chat calls


def fake_urlopen(req, timeout=None):
    if not running:
        raise urllib.error.URLError("connection refused")
    body = json.loads(req.data)
    if body["model"] not in installed:
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", None, io.BytesIO(b'{"error": "not found"}'))
    if req.full_url.endswith("/api/show"):
        return io.BytesIO(json.dumps({"capabilities": CAPS[body["model"]]}).encode())
    chats.append(body)
    answer = json.dumps({"choice": 1, "reason": "confirm"})
    return io.BytesIO(json.dumps({"message": {"content": answer}, "done": True}).encode() + b"\n")


def run(selected, have, up=True):
    global installed, running
    installed, running = set(have), up
    chats.clear()
    llm.MODEL = selected
    return unstick.ask(np.zeros((1440, 2560, 3), np.uint8), [], "test", [])


llm.urllib.request.urlopen = fake_urlopen
llm.DATA = Path(tempfile.mkdtemp())  # keep the dashboard's real history out of this
llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"

check("every dashboard choice is covered", set(WANT), set(llm.MODELS))
for selected in llm.MODELS:
    what, _, _ = run(selected, llm.MODELS)
    check(f"{selected} selected: the model asked", [c["model"] for c in chats], [WANT.get(selected)])
    check(f"{selected} selected: it gets the screenshot", [len(c["messages"][1].get("images", [])) for c in chats], [1])
    check(f"{selected} selected: its choice is pressed", what, unstick.BUTTONS[0][1])
    check(f"{selected} selected: the selection is kept", llm.MODEL, selected)

what, _, reason = run("qwen3:14b", {"qwen3:14b"})
check("no vision model installed: nothing asked, nothing pressed", (chats, what), ([], None))
check("no vision model installed: says how to get it", f"ollama pull {VL}" in reason, True)

what, _, reason = run("qwen3:14b", llm.MODELS, up=False)
check("Ollama not running: nothing pressed, says so", (what, reason.startswith("no answer")), (None, True))

print(f"test_unstick: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
