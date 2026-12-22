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

print(f"test_unstick: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
