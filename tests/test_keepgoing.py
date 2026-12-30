"""When the watcher starts the bot again, loads the room again, waits, or ends (run: python -m tests.test_keepgoing)."""

import json
import tempfile
import time
from pathlib import Path

from stsbot import giveup as gu
from stsbot.ocr import Line
from tools import keepgoing as kg
from tools.keepgoing import MIN, Facts, Keeper

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def play(k, minutes, make, start=0.0, step=0.5):
    """What it does, as (minute, action)."""
    out, m = [], start
    while m < start + minutes:
        what, _ = k.look(m * MIN, make(m))
        if what:
            out.append((round(m), what))
        if what == "end":
            break
        m += step
    return out


def busy(m):
    return Facts(lines=[f"10:00:00 turn {int(m)}  HP {int(m * 7) % 80}/80"], floor=int(m / 5))


check("a bot that plays is left alone for hours", play(Keeper(0), 600, busy), [])
gone = lambda m: Facts(running=False, state="playing")
tries = play(Keeper(0), 200, gone)
check("a bot that stopped is started after 6 minutes, three times, then once an hour",
      tries, [(6, "start"), (12, "start"), (18, "start"), (78, "start"), (138, "start"), (198, "start")])
check("it ends when nothing helped for a day", (play(Keeper(0), 3000, gone, step=1)[-1][1],
                                                20 * 60 < play(Keeper(0), 3000, gone, step=1)[-1][0] < 26 * 60), ("end", True))

# stuck: it runs, and says the same things over and over
loop = lambda m: Facts(lines=[f"10:{int(m) % 60:02d}:00 unstick 1/3 (the map screen): pressing Skip [{m:.1f}s]",
                              f"10:{int(m) % 60:02d}:00 route: next monster (room 3 of 15) {m:.2f}"], floor=3)
check("a stuck run: the bot is started again, then the run is given up at 15 minutes; if that did not help, once an hour",
      play(Keeper(0), 130, loop), [(8, "start"), (15, "give up"), (24, "start"), (32, "start"), (40, "start"),
                                (75, "give up"), (84, "start"), (92, "start"), (100, "start")])
talk = lambda m: Facts(lines=[f"event: at the well chose Drink, thought {int(m * 2)}", "ding: stuck (the event screen)"], floor=7)
check("new words in a loop with the model are no progress", play(Keeper(0), 17, talk), [(10, "start"), (16, "give up")])
brew = lambda m: Facts(lines=[f"turn {4 + int(m)}  HP 77/91 block 0  energy 3/3  hand [Strike({int(m * 7) % 5}), Spore Mind(1)]  enemies "
                              f"[81/127 intent 13]", f"fight choice: end the turn, thought {int(m * 3)}"], floor=8, run=(77, 99))
check("run 6: the same turn again and again, with other hands and words", play(Keeper(0), 17, brew), [(10, "start"), (16, "give up")])
check("damage done in a long turn is progress", kg.fight_state("turn 4  HP 1/2 hand [] enemies [81/127 intent 13; 0/9]"), ("81", "0"))
fight = lambda m: Facts(lines=[f"turn {int(m / 2)}  HP 40/80 block 0  hand []  enemies [{200 - int(m / 5)}/240 intent 9]"], floor=17, run=(40, 99))
check("a boss fight of 40 minutes with the same HP is not stuck", play(Keeper(0), 40, fight), [])
check("a stuck screen after a good start of the run", play(Keeper(0), 60, lambda m: busy(m) if m < 30 else Facts(
    lines=["ding: stuck (x)"], floor=6)), [(38, "start"), (45, "give up"), (54, "start")])


def twice(m):
    """Stuck, given up at 15; the new run gets to floor 5 and is stuck again."""
    return loop(m) if m < 16 else busy(m) if m < 60.5 else Facts(lines=["this screen needs you; stopping"], running=False, floor=12)


check("the next run may be given up too once it has got somewhere", [w for _, w in play(Keeper(0), 80, twice)],
      ["start", "give up", "start", "start", "give up"])
k = Keeper(0)
play(k, 16, loop)
k.result(15 * MIN, "not given up")
check("the game did not go along: an hour of peace", play(k, 70, loop, start=16)[0], (75, "give up"))

# not a stuck run
k, did = Keeper(0), []
for m in range(100):
    what, _ = k.look(m * MIN, Facts(running=False, why="watchdog: silent", floor=8, lines=["ding: stuck (x)"]))
    if what:
        did.append(what)
        k.result(m * MIN, "no memory")
check("no memory to start the bot: tried again and again, the run is kept", (set(did), len(did) > 5), ({"start"}, True))
wake = lambda m: Facts(running=False, lines=["found the game", "Traceback"], floor=4)
check("a bot that crashes: started again, the run is kept", {w for _, w in play(Keeper(0), 100, wake)}, {"start"})
check("a pop-up in front of the game: the run is kept", {w for _, w in play(Keeper(0), 100, lambda m: Facts(
    state="paused", why="game is not the window in front", lines=["ding: stuck (x)"], floor=4))}, {"start"})
check("new messages, HP changes, but the same floor for more than an hour: started again, not given up",
      play(Keeper(0), 80, lambda m: Facts(lines=[f"turn {int(m * 2)}", "ding: stuck (x)"], floor=9, run=(int(m), 0))), [(76, "start")])

# left alone
check("the Stop button is respected", play(Keeper(0), 600, lambda m: Facts(running=False, state="stopped", why="Stop button")), [])
check("so is a hold, and the clock starts after it", play(Keeper(0), 60, lambda m: Facts(running=False, held=m < 40)), [(46, "start"), (52, "start"), (58, "start")])
check("so is someone at the mouse", play(Keeper(0), 60, lambda m: Facts(state="paused", why="mouse moved", pointer=(m, 0))), [])
check("a pause with nobody there is not", play(Keeper(0), 16, lambda m: Facts(state="paused", why="game is not the window in front")), [(15, "start")])
check("a locked screen is waited for", play(Keeper(0), 600, lambda m: Facts(state="paused", locked=True)), [])

# the end
check("the game crashed: on it goes once it is open again", play(Keeper(0), 60, lambda m: Facts(
    running=m < 5, game=m < 5 or m > 40, crashed=5 <= m < 15)), [(46, "start"), (52, "start"), (58, "start")])
k = Keeper(0)
play(k, 45, lambda m: Facts(running=m < 5, game=m < 5 or m > 40, crashed=5 <= m < 15))
was = k.returned
k.result(45 * MIN, "not ours")
check("opened again for a run of the user's: an hour of peace", (was, play(k, 50, lambda m: Facts(running=False), start=45)), (True, []))
play(k, 1, lambda m: Facts(), start=100)
check("once the bot plays, the crash is over", k.returned, False)
check("the game was closed", play(Keeper(0), 60, lambda m: Facts(running=m < 5, game=m < 5)), [(16, "end")])
check("a moment without the game's window is not that", play(Keeper(0), 30, lambda m: Facts(**{**busy(m).__dict__, "game": not 5 < m < 9})), [])
check("the disk is full", play(Keeper(0), 10, lambda m: Facts(free_gb=9)), [(0, "end")])
check("macOS took the permissions away", play(Keeper(0), 10, lambda m: Facts(allowed=False)), [(0, "end")])
check("little memory: the model is unloaded, not every ten seconds",
      play(Keeper(0), 30, lambda m: Facts(**{**busy(m).__dict__, "free_memory": 9, "lines": [f"map: room {int(m * 2)}"], "floor": int(m) + 1})), [(0, "memory"), (20, "memory")])
check("in a fight the bot is only stopped once almost none is left",
      [Keeper(0).look(0, Facts(lines=["turn 2  HP 60/80  enemies [40/60 intent 5]", "  LLM: Strike"], free_memory=n))[0] for n in (9, 4)],
      ["", "memory"])
check("11% free is enough outside a fight", Keeper(0).look(0, Facts(lines=["map: room 1"], free_memory=11))[0], "")
check("nor while the lessons are written", [Keeper(0).look(0, Facts(lines=["review: reading the run"], free_memory=9, reviewing=r))[0]
      for r in (True, False)], ["", "memory"])
tmp = Path(tempfile.mkdtemp())
(tmp / kg.HOLD).write_text(json.dumps({"until": 1000}))
(tmp / "installing.json").write_text(json.dumps({"t": 2000}))
check("a hold and a note, until they are old", [kg.held(t, tmp) for t in (900, 1100 + kg.NOTE + 2000, 2100)], [True, False, True])

from stsbot import llm

calls, free = [], [30, 30, 50, 70]
llm.unload = lambda: calls.append("unload")
check("the model is unloaded until there is room", (kg.room_to_start(lambda: free.pop(0), lambda s: None), calls, free), (True, ["unload"], []))
check("no room: not started", kg.room_to_start(lambda: 40, lambda s: None), False)
check("room enough: the model stays", (kg.room_to_start(lambda: 80), calls), (True, ["unload"] * 2))

# ---------- giving up
W, H = 1867, 1050
gu.pause = lambda s: None
MENU = [("Resume", 0.40), ("Settings", 0.47), ("Give Up", 0.55), ("Save and Quit", 0.62)]
ASK = [("Give up this run?", 0.4), ("Yes", 0.55), ("No", 0.62)]
END = [("Defeated!", 0.3), ("Main Menu", 0.87)]


def lines(rows):
    return [Line(t, (900, int(y * H), 100, 20), 1.0) for t, y in rows]


class Game:
    def __init__(self, menu=MENU, window=False, ask=ASK, after=END):
        self.now, self.menu, self.window, self.ask, self.after, self.pressed = [("Some screen", 0.5)], menu, window, ask, after, []

    def look(self):
        return lines(self.now), W, H

    def press(self, what):
        self.pressed.append(what if what == "esc" else what.text)
        if what == "esc":
            if self.window:
                self.window = False
            else:
                self.now = self.menu
        elif what.text == "Give Up":
            self.now = self.ask
        elif what.text == "Yes":
            self.now = self.after


def end(game, **kw):
    return gu.give_up(game.look, game.press, say=lambda m: None, wait=0.01, **kw), game.pressed


check("Escape, Give Up, Yes", end(Game()), (True, ["esc", "Give Up", "Yes"]))
check("a window in the way is closed first", end(Game(window=True)), (True, ["esc", "esc", "Give Up", "Yes"]))
check("without a question", end(Game(ask=END)), (True, ["esc", "Give Up"]))
check("the button not read as it should be: nothing is clicked", end(Game([("Resume", 0.4), ("Giwe Up", 0.55), ("Save and Quit", 0.62)])),
      (False, ["esc"]))
check("a question that is not understood is closed", end(Game(ask=[("Sure?", 0.4), ("Ja", 0.5)])), (False, ["esc", "Give Up", "esc"]))
check("Yes was pressed, and the end has an unknown screen: the run is over", end(Game(after=[("Novelty", 0.3)])), (True, ["esc", "Give Up", "Yes"]))
check("the question stays: it is not", end(Game(after=ASK)), (False, ["esc", "Give Up", "Yes"]))
check("a pause menu that speaks of others: nothing is clicked", end(Game(MENU + [("Disconnect", 0.7)])), (False, ["esc", "esc"]))
done = Game()
done.now = END
check("the run is over already", end(done), (True, []))

root = Path(tempfile.mkdtemp())
(root / "data").mkdir()
(root / "logs").mkdir()
(root / "data" / "run.json").write_text(json.dumps({"floor": 7, "act": 1, "hp": 33, "gold": 5, "reviewed": False}))
(root / "data" / "bot_says.json").write_text(json.dumps({"lines": ["a", "ding: stuck (x)"]}))
(root / "logs" / "keepgoing.txt").write_text("start: nothing new")
out = gu.write_down("floor 7: no progress", None, lines([("Strange Screen", 0.5)]), W, H, root)
gu.finish(out, True, root)
rec = json.loads((root / "stuck_runs" / "list.jsonl").read_text())
check("what is written down", (rec["floor"], rec["hp"], rec["why"], rec["given_up"], rec["last_messages"][-1]),
      (7, 33, "floor 7: no progress", True, "ding: stuck (x)"))
check("with the words on the screen and what was tried", ("Strange Screen" in (out / "words.txt").read_text(),
                                                          "nothing new" in (out / "tried.txt").read_text()), (True, True))
check("no lessons from a run that was given up", json.loads((root / "data" / "run.json").read_text())["reviewed"], True)

# ---------- only a solo run
from stsbot import solo  # noqa: E402
from stsbot.run import TopBar  # noqa: E402

path = root / "data" / "solo.json"


def bar(floor, hp=60, gold=120, max_hp=80):
    return TopBar(hp=hp, max_hp=max_hp, gold=gold, floor=floor)


def surely(b, now, words=()):
    return solo.why_not(lines([(w, 0.5) for w in words]), b, now, path) == ""


def begun(*floors, t=1000.0):
    s = solo.Solo(path)
    s.begin(t)
    for f in floors:
        s.look(bar(f), t)
    return s


check("a run that the bot did not begin", surely(bar(9), 1000), False)
s = begun(1, 2, 3, 4)
check("the run it began, still there", surely(bar(4), 1060), True)
check("hours later too, with other HP", surely(bar(4, hp=20), 9000), True)
check("another floor, gold or max HP: not sure", [surely(b, 1060) for b in (bar(5), bar(4, gold=99), bar(4, max_hp=70))], [False] * 3)
check("a top bar that is not read: not sure", surely(TopBar(hp=60, max_hp=80, floor=4), 1060), False)
check("the screen speaks of teammates", surely(bar(4), 1060, ["Waiting for teammates"]), False)
begun(1)
check("floor 1 looks the same in every run: only right after", [surely(bar(1), t) for t in (1100, 1300)], [True, False])
s = begun(1, 2, 3)
s.look(bar(9), 1010)
s.look(bar(3), 1011)
check("one misread floor", surely(bar(3), 1012), True)
for _ in range(solo.MISSES):
    s.look(bar(9), 1020)
check("another run on screen: forgotten for good", (surely(bar(9), 1021), surely(bar(3), 1021)), (False, False))
s = begun(1, 2, 3)
for n in [2] * solo.MISSES + [4, 6, 8, 11, 13]:  # run 9: read as 3 on floor 2, then not read in every other room
    s.look(bar(n), 1022)
check("floors misread or missed are no other run", surely(bar(13), 1023), True)
said = [s.look(bar(30, gold=5, max_hp=70), 1024) for _ in range(solo.MISSES)]
check("it says why a run no longer counts", (said[:-1], "it had floor 13" in said[-1] and "now floor 30" in said[-1]), ([""] * 4, True))
begun(1, 2, 3)
s = solo.Solo(path)  # the bot is started again
s.look(bar(4), 1030)
check("after a new start the next floor is no proof", surely(bar(4), 1030), False)
s.look(bar(3), 1031)
s.look(bar(4), 1032)
check("the same run is, and it is followed again", surely(bar(4), 1033), True)
s.doubt(1040)
for _ in range(solo.MISSES):
    s.look(bar(4, gold=5), 1041)
check("the user had the mouse, and it is another run", surely(bar(4, gold=5), 1042), False)
begun(1, 2, 3).end()
check("the run is over", surely(bar(3), 1001), False)

from types import SimpleNamespace as NS  # noqa: E402

from stsbot import bot as botmod  # noqa: E402


def embarks(*screens, mapping="plan", took_over=False):
    """The menus in this order, played by the real menu step: does the run that follows count as solo?"""
    b = botmod.Bot.__new__(botmod.Bot)
    b.win, b.mapping, b.max_runs, b.runs_started, b.single, b.solo = None, mapping, None, 0, False, solo.Solo(path)
    b.say, b.log, b.guard, b.remember_pointer, b.move = (lambda *a, **k: None,) * 5
    b.review_unreviewed = lambda *a, **k: None
    b.state = NS(ascension=0, new_run=lambda: None, deck=NS(cards=[]))
    b.watch = NS()  # used by wait_until_free where the turn watch is in
    b.solo.begin(1000)
    for kind, words in screens:
        if took_over and kind == "char_select":
            b.text_last, b.text_proof = {}, {}
            b.pointer, b.still_secs, b.text_cache, b.intent_cache, b.clear_intents, b.intent_seen = lambda: (0, 0), 0, {}, {}, set(), {}
            b.wait_until_free("mouse moved")
        b.menu_step(kind, None, lines([(w, 0.5) for w in words]), W, H)
    return solo.load(path) is not None


botmod.pause = lambda s: None
botmod.inputs = NS(click=lambda *a: None)
botmod.is_foreground = lambda w: True
botmod.set_state = lambda *a: None
SINGLE, PICK = ("main_menu", ["Singleplayer", "Multiplayer"]), ("char_select", ["Ironclad"])
check("only a run begun through Singleplayer by the bot is a solo run", [embarks(SINGLE, ("mode_select", ["Standard"]), PICK),
      embarks(PICK), embarks(("main_menu", ["Multiplayer"]), PICK), embarks(SINGLE, PICK, mapping="teammates"),
      embarks(SINGLE, PICK, took_over=True)], [True, False, False, False, False])


def reviews(*ends):
    """Bots started one after the other on the game over screen: how many reviews began, and whether the run counts as reviewed."""
    s, began = NS(reviewed=False, review_tries=0, review_at=0.0, deck=NS(cards=[]), build="", save=lambda: None), []

    def review(*a, **k):
        began.append(s.review_at > 0 and not s.reviewed)
        if ends[len(began) - 1]:
            raise ends[len(began) - 1]
    botmod.review_last_run = review
    for _ in ends:
        b = botmod.Bot.__new__(botmod.Bot)
        b.state, b.say, b.live = s, lambda *a: None, NS(lessons=lambda *a: None)
        try:
            s.reviewed or b.learn(False)
        except KeyboardInterrupt:
            pass
    return began, s.reviewed


check("a review that was cut off is done once more", reviews(KeyboardInterrupt(), None, None), ([True, True], True))
check("a review that fails is not", reviews(ValueError(), None), ([True], True))

print(f"test_keepgoing: {passed} passed, {failed} failed")
raise SystemExit(failed > 0)
