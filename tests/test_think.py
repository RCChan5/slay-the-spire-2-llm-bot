"""Longer thinking for elites, bosses, card picks and routes, with a fake Ollama (run: python -m tests.test_think)."""

import io
import json
import sys
import tempfile
import time
from pathlib import Path

from stsbot import brain, llm, now, pathplan as pp
from stsbot.cards import effects_for
from stsbot.draft import Deck
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy, Offer

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


llm.DATA = Path(tempfile.mkdtemp())
llm.LIVE_FILE, llm.HISTORY_FILE = llm.DATA / "live.json", llm.DATA / "history.jsonl"
sent, limits, replies, told = [], [], [], []


def line(content="", thinking="", done=False):
    return json.dumps({"message": {"content": content, "thinking": thinking}, "done": done,
                       "prompt_eval_count": 900}).encode() + b"\n"


def fake_urlopen(req, timeout=None):
    sent.append(json.loads(req.data))
    limits.append(timeout)
    r = replies.pop(0)
    if isinstance(r, Exception):
        raise r
    return io.BytesIO(b"".join(r))


def ask(*rs, **k):
    replies[:] = rs
    sent.clear(), limits.clear(), told.clear()
    return llm.ask("s", "u", kind="card pick, floor 3", **k)


llm.urllib.request.urlopen = fake_urlopen
llm.tell = told.append
GOOD = [line(thinking="hm"), line('{"ok": 1}'), line(done=True)]
RAN_OUT = [line(thinking="hm"), line(done=True)]  # all the room went into thinking: no answer

check("light thinking as before", (ask(GOOD), [c["think"] for c in sent], limits, told), ({"ok": 1}, ["low"], [llm.TIMEOUT], []))
light = sent[0]["options"]
check("longer thinking", (ask(GOOD, careful=True), [c["think"] for c in sent], limits),
      ({"ok": 1}, [llm.CAREFUL_THINK], [llm.CAREFUL_TIMEOUT]))
check("at least as much room for it", sent[0]["options"]["num_predict"] >= light["num_predict"], True)
check("the same window, so Ollama does not load the model again", sent[0]["options"]["num_ctx"], light["num_ctx"])
check("the window holds the longest question (about 5500 tokens), the thinking and the answer",
      light["num_ctx"] >= 5500 + sent[0]["options"]["num_predict"], True)
check("the log says so first", told, ["  thinking longer: card pick, floor 3"])
check("the log knows", (llm.last["gave_up"], llm.last["think"], llm.last["tokens"]), (False, llm.CAREFUL_THINK, 900))
check("ran out: asked again lightly", (ask(RAN_OUT, GOOD, careful=True), [c["think"] for c in sent], llm.last["gave_up"]),
      ({"ok": 1}, [llm.CAREFUL_THINK, "low"], True))
check("and says so", len(told), 2)
check("Ollama silent: not asked twice", (ask(TimeoutError("timed out"), GOOD, careful=True), len(sent)), (None, 1))
check("one wait stays below the dashboard's 'Stuck?'", max(llm.CAREFUL_TIMEOUT, llm.TIMEOUT) + 15 < now.STUCK, True)
check("the window also holds light thinking", light["num_ctx"] >= 5500 + light["num_predict"], True)
LONG = {**llm.OPTIONS, "num_predict": 1800}
check("a review that ran out: once more without thinking", (ask(RAN_OUT, GOOD, options=LONG), [c["think"] for c in sent], len(told)), ({"ok": 1}, ["low", False], 1))
check("a cut-off review answer is not empty: no second question", (ask([line(thinking="hm"), line('{"ok'), line(done=True)], GOOD, options=LONG), len(sent)), (None, 1))
check("a fight question that ran out is not asked again here", (ask(RAN_OUT, GOOD), len(sent)), (None, 1))
keep, llm.SLOW = llm.SLOW, -1
check("a slow answer is mentioned, so the next wait starts anew", (ask(GOOD), told), ({"ok": 1}, ["  Qwen4 took 0 s"]))
llm.SLOW = keep
check("the dashboard still says fighting", now.activity(["turn 3 (x)", "  thinking longer: elite fight, turn 3"])[0], "Fighting")

ask(GOOD, quick=True)
check("quick: no thinking, the makers' sampling, the same window", (sent[0].get("think", "left out"), sent[0]["options"]["temperature"],
      sent[0]["options"]["num_predict"], sent[0]["options"]["num_ctx"]), (False, 0.7, 400, light["num_ctx"]))
had, llm.THINK = llm.THINK, {llm.MODEL: False}
ask(GOOD)
check("no thinking has to be asked for: left out, Qwen4 thinks at its own level", sent[0].get("think", "left out"), False)
llm.THINK = had

# a slow stream: cut off at the limit, then the light answer counts
keep, llm.CAREFUL_TIMEOUT = llm.CAREFUL_TIMEOUT, 0.05


class Slow:
    def __enter__(self): return self
    def __exit__(self, *a): pass

    def __iter__(self):
        while True:
            time.sleep(0.02)
            yield line(thinking="hm")


real = llm.urllib.request.urlopen
llm.urllib.request.urlopen = lambda req, timeout=None: Slow() if timeout == 0.05 else fake_urlopen(req, timeout)
busy = llm.busy
check("cut off in time, then light", (ask(GOOD, careful=True), llm.last["gave_up"]), ({"ok": 1}, True))
check("the log knows how much was written, and when it began", (llm.last["wrote"], llm.last["thought"], llm.last["asked"]), (2, 2, 2))
check("the waiting is counted once", 0.05 <= llm.busy - busy < 1 and abs(llm.busy - busy - llm.last["seconds"]) < 0.01, True)
llm.urllib.request.urlopen, llm.CAREFUL_TIMEOUT = real, keep

# ---------- which decisions get it
asked, answers = [], []
llm.CAREFUL_FOR = ("fight", "pick", "route")  # whatever the bot plays with


def fake_ask(system, user, model=None, kind="", options=None, careful=False, quick=False):
    asked.append((kind, careful))
    return answers.pop(0) if answers else None


llm.ask = fake_ask
strike = Card("Strike", 1, 0.4, 0.82)
strike.effects = effects_for("Strike", "Deal 6 damage.", "Attack")
c = Combat(50, 80, 0, 3, 3, 2, [strike], [Enemy(60, 60, 0.7, 0.7, 9, 1)])
options = []
best = plan_turn(c, options)
for room, want in (("normal", ("fight, turn 2", False)), ("elite", ("elite fight, turn 2", True)),
                   ("boss", ("boss fight, turn 2", True))):
    asked.clear()
    brain.decide_fight(c, options, [""], [], best, room=room)
    check(f"{room} fight", asked, [want])
for gave_up in (False, True):
    asked.clear()
    answers[:] = [{"plan": [{"card": "Zzz"}]}, {"plan": [{"card": "Strike", "target": 1}]}]
    llm.last["gave_up"] = gave_up
    brain.decide_fight(c, options, [""], [], best, room="boss")
    check(f"asked again after an illegal play, ran out before: {gave_up}", [a[1] for a in asked], [True, not gave_up])
llm.last["gave_up"] = False
asked.clear()
brain.decide_pick([Offer("Bash", 2, "Attack", "Deal 8 damage.", 0.3, 0.4)], Deck.starter(), 3, "flexible", None, True, 60, 80, 0)
st = pp.State(1, 70, 80, 99, False)
nodes = [pp.Node(k, 0, 0.0, u) for k, u in (("enemy", [2]), ("unknown", [2]), ("rest", []))]
pp.pick_route(pp.top_routes(nodes, [0, 1], st), st, "starter")
check("card picks and routes", asked, [("card pick, floor 3", True), ("route, act 1", True)])
llm.CAREFUL_FOR = ()
asked.clear()
brain.decide_fight(c, options, [""], [], best, room="boss")
brain.decide_pick([Offer("Bash", 2, "Attack", "Deal 8 damage.", 0.3, 0.4)], Deck.starter(), 3, "flexible", None, True, 60, 80, 0)
pp.pick_route(pp.top_routes(nodes, [0, 1], st), st, "starter")
check("set aside: light thinking everywhere", [a[1] for a in asked], [False, False, False])

print(f"test_think: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
