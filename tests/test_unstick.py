"""Qwen4 is the only model used, also for the unstick step and old saved settings, with a stand-in for Ollama (run: python -m tests.test_unstick)."""

import io
import json
import subprocess
import sys
import tempfile
import urllib.error
from pathlib import Path

import numpy as np

from stsbot import dashboard, llm, unstick

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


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
        return io.BytesIO(json.dumps({"capabilities": ["completion", "vision", "tools", "thinking"]}).encode())
    chats.append(body)
    answer = json.dumps({"choice": 1, "reason": "confirm"})
    return io.BytesIO(json.dumps({"message": {"content": answer}, "done": True}).encode() + b"\n")


def run(have, up=True):
    global installed, running
    installed, running = set(have), up
    chats.clear()
    return unstick.ask(np.zeros((1440, 2560, 3), np.uint8), [], "test", [])


llm.urllib.request.urlopen = fake_urlopen
llm.DATA = Path(tempfile.mkdtemp())  # keep the dashboard's real history out of this
llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"

check("Qwen4 is the only choice", [m.split(":")[0] for m in llm.MODELS], ["qwen4"])
check("the default is that choice", list(llm.MODELS), [llm.MODEL])
for platform, want in (("darwin", "qwen4:35b-a3b-nvfp4"), ("win32", "qwen4:35b-a3b-q4_K_M")):
    out = subprocess.run([sys.executable, "-c", f"import sys, json, urllib.request; sys.platform = {platform!r}\n"
                          "from stsbot import llm; print(llm.MODEL, *llm.MODELS, *llm.THINK.get(llm.MODEL, ''), sep='|')"],
                         capture_output=True, text=True).stdout.strip()
    check(f"{platform}: its build of Qwen4, thinking a little", out, f"{want}|{want}|l|o|w")

what, _, _ = run(llm.MODELS)
check("unstick asks Qwen4", [c["model"] for c in chats], [llm.MODEL])
check("with light thinking", [c.get("think") for c in chats], ["low"])
check("it gets the screenshot", [len(c["messages"][1].get("images", [])) for c in chats], [1])
check("its choice is pressed", what, unstick.BUTTONS[0][1])

what, _, reason = run({"qwen3:14b", "qwen3-vl:8b-instruct"})
check("only older models installed: nothing asked, nothing pressed", (chats, what), ([], None))
check("only older models installed: says how to get Qwen4", f"ollama pull {llm.MODEL}" in reason, True)

what, _, reason = run(llm.MODELS, up=False)
check("Ollama not running: nothing pressed, says so", (what, reason.startswith("Ollama is not answering")), (None, True))

dashboard.SETTINGS = llm.DATA / "settings.json"
check("no saved settings: Qwen4", dashboard.load_settings()["model"], llm.MODEL)
for old in ("qwen3:14b", "qwen3-vl:8b-instruct", "qwen3.6:35b-a3b-q4_K_M", None):
    dashboard.SETTINGS.write_text(json.dumps({"draw": False, "model": old}), encoding="utf-8")
    s = dashboard.load_settings()
    check(f"{old} saved: Qwen4 is used, the rest is kept", (s["model"], s["draw"]), (llm.MODEL, False))
dashboard.api_settings(dashboard.SettingsIn(draw=True, still=5, model="qwen3:14b"))
check("an old page saves an older model: Qwen4 is stored", json.loads(dashboard.SETTINGS.read_text())["model"], llm.MODEL)

# The model's memory: loaded again only once it holds much more than its own size.
sent: list[str] = []
sizes = {"/api/ps": 24e9, "/api/tags": 36e9}


def memory_urlopen(req, timeout=None):
    url = req if isinstance(req, str) else req.full_url
    path = url[url.index("/api"):]
    sent.append(path)
    if path in sizes:
        return io.BytesIO(json.dumps({"models": [{"name": llm.MODEL, "size": sizes[path]}]}).encode())
    if path == "/api/generate":
        check("unloading names the model and keeps nothing", json.loads(req.data), {"model": llm.MODEL, "keep_alive": 0})
    return io.BytesIO(b'{"message": {"content": "{}"}, "done": true}')


llm.urllib.request.urlopen = memory_urlopen
check("normal size: left alone", (llm.free_memory(), "/api/generate" in sent), ("", False))
sizes["/api/ps"] = 45e9
sent.clear()
check("45 GB instead of 24: unloaded, then loaded again", (llm.free_memory()[-12:], sent),
      ("loaded again", ["/api/ps", "/api/tags", "/api/generate", "/api/chat", "/api/ps"]))
sent.clear()
check("still as big when freshly loaded: not again after every fight", (llm.free_memory(), "/api/generate" in sent), ("", False))
sizes["/api/ps"] = 0
sent.clear()
check("not loaded: nothing to do", (llm.free_memory(), "/api/generate" in sent), ("", False))

# ---------- run 25: "Choose a Pack" looked new at every look, and the same card was pressed three times
from stsbot import unstick  # noqa: E402

PACK = ("Armaments", "Attack", "Choose a Pack", "Deal 12 damage", "Howl from Beyond", "Perfected Strike", "awaken")
check("small text read differently: the same screen", unstick.alike(("unknown", PACK), ("unknown", (
    "Armaments", "Attack", "Choose a Pack", "Deal I2 darnage", "Howl from Beyond", "Perfected Strike"))), True)
check("another screen is another one", [unstick.alike(("unknown", PACK), x) for x in (
    ("map", PACK), ("unknown", PACK[:4]), ("unknown", ()), ("unknown", ("Loot!", "Proceed", "Add a card to your deck")))], [False] * 4)
asked = []
llm.problem, llm.ask = lambda: "", lambda system, user, **k: asked.append(user) or {"choice": 1, "reason": "x"}
unstick.ask(np.zeros((90, 160, 3), dtype=np.uint8), [], "why", [], "unknown", ["Howl", "Howl"])
check("the model is told what did not help before", "Howl (2 times)" in asked[0], True)

# the two screens of that run: texts with their places, as read on the Mac
from stsbot import bot as botmod  # noqa: E402
from stsbot.ocr import Line  # noqa: E402
from stsbot.draft import Deck  # noqa: E402
from types import SimpleNamespace as NS  # noqa: E402


def seen(*texts):
    return [Line(t, (int(x * 1867) - 20, int(y * 1050) - 8, 40, 16), 1.0) for t, x, y in texts]


CLOSED = seen(("Choose a Pack", .499, .248), ("Perfected Strike", .422, .373), ("Molten Fist", .631, .373), ("Sword Boomerang", .613, .407),
              ("Armaments", .404, .406), ("Howl from Beyond", .386, .439), ("Spite", .594, .44), ("Attack", .386, .585), ("Attack", .595, .585),
              ("Deal 18 damage to ALL", .386, .612), ("Deal 5 damage.", .594, .629), ("...awaken...", .377, .9))
OPENED = seen(("Howl from Beyond", .291, .39), ("Armaments", .499, .39), ("Perfected Strike", .707, .39), ("Attack", .291, .573),
              ("Skill", .499, .573), ("Attack", .707, .573))
packs = botmod.read_packs(CLOSED, 1867, 1050)
check("the cards of both packs", [sorted(p[2]) for p in packs],
      [["Armaments", "Howl from Beyond", "Perfected Strike"], ["Molten Fist", "Spite", "Sword Boomerang"]])
check("closed, opened, a card reward", [botmod.pack_opened(x, 1867, 1050) for x in (CLOSED, OPENED, [*OPENED, *seen(("Skip", .5, .85))])],
      [False, True, False])

UPGRADE = seen(("73/80", .117, .036), ("Confirm Card to Upgrade", .503, .202), ("73/80", .249, .698), ("33/57", .749, .698), ("2/3", .084, .824),
               ("1", .309, .843), ("1", .397, .813), ("1", .490, .805), ("2", .578, .823), ("Strike", .364, .845), ("Strike", .453, .821),
               ("Strike", .546, .82), ("Perfected Strike", .634, .845), ("End Turn 2", .892, .831))
b, clicks = botmod.Bot.__new__(botmod.Bot), []
b.play, b.prompt_tries, b.pending_play, b.win = True, 0, set(), None
b.state, b.watch = NS(deck=Deck.starter()), NS(gone=[])
b.say, b.log, b.move = lambda m: None, lambda **k: None, lambda *a: None
b.guard = b.remember_pointer = lambda: None
b.frame, b.read = lambda: np.zeros((90, 160, 3), dtype=np.uint8), lambda img: (UPGRADE, 1867, 1050)
kept = botmod.inputs, botmod.pause, botmod.cv2.imwrite
botmod.inputs, botmod.pause, botmod.cv2.imwrite = NS(click=lambda win, x, y: clicks.append((round(x, 2), round(y, 2)))), lambda s: None, lambda *a: True
prompt = botmod.read_prompt("Confirm Card to Upgrade")
for _ in range(2):
    b.hand_prompt_step(b.frame(), UPGRADE, 1867, 1050, prompt)
botmod.inputs, botmod.pause, botmod.cv2.imwrite = kept
check("Confirm without a card chosen: the check mark, then a card of the hand and the check mark",
      (clicks[0], clicks[1][1] > 0.85, clicks[2]), ((0.95, 0.72), True, (0.95, 0.72)))

print(f"test_unstick: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
