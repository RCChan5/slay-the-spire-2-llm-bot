"""Windows and Mac parts: which one is picked, and the Mac's window and mouse arithmetic, with stand-ins for the
system calls (run: python -m tests.test_platform). Needs no game and runs on any system."""

import ctypes
import importlib
import sys
import types
from types import SimpleNamespace

import numpy as np

import mss  # noqa: F401  (loaded before sys.platform is faked: it looks at it too)
import psutil  # noqa: F401
import stsbot.ocr as ocr

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


# ---------- which system's code is used
class AnyDll:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return lambda *a: 0


real_platform = sys.platform
real_ctypes = {n: getattr(ctypes, n, None) for n in ("WinDLL", "WINFUNCTYPE")}


def load(platform):
    """stsbot.window and stsbot.inputs as they come out on that system."""
    for m in [m for m in sys.modules if m.startswith(("stsbot.window", "stsbot.inputs"))]:
        del sys.modules[m]
    sys.platform = platform
    try:
        return importlib.import_module("stsbot.window"), importlib.import_module("stsbot.inputs")
    finally:
        sys.platform = real_platform


if real_platform != "win32":
    ctypes.WinDLL, ctypes.WINFUNCTYPE = AnyDll, ctypes.CFUNCTYPE
window, inputs = load("win32")
check("Windows: window code", window._system.__name__, "stsbot.window_win")
check("Windows: mouse code", inputs._system.__name__, "stsbot.inputs_win")
if real_platform != "win32":
    for n, v in real_ctypes.items():
        setattr(ctypes, n, v) if v else delattr(ctypes, n)

window, inputs = load("darwin")
check("Mac: window code", window._system.__name__, "stsbot.window_mac")
check("Mac: mouse code", inputs._system.__name__, "stsbot.inputs_mac")
for name in ("find_game", "is_foreground", "bring_to_front", "grab", "GameWindow"):
    check(f"window.{name} is there", hasattr(window, name), True)
for name in ("move", "move_px", "click", "drag", "polyline", "wheel", "key", "cursor_pos", "NotInFront"):
    check(f"inputs.{name} is there", hasattr(inputs, name), True)

try:
    sys.platform = "darwin"
    check("Mac: text is read through ONNX Runtime", ocr.Ocr().device, "onnx")
    sys.platform = "win32"
    check("Windows: text is read on the GPU", ocr.Ocr().device, "gpu:0")
finally:
    sys.platform = real_platform
check("a chosen device is kept", ocr.Ocr(device="gpu:1").device, "gpu:1")

# Results of both kinds of reader come out as the same lines, back in the size before `scale`.
corners = [[20, 40], [220, 40], [220, 80], [20, 80]]
onnx, paddle = ocr.Ocr(device="onnx"), ocr.Ocr(device="gpu:0")
onnx._ocr = lambda img: SimpleNamespace(txts=("Strike", " "), scores=(0.9, 0.1), boxes=np.array([corners, corners]))
paddle._ocr = SimpleNamespace(predict=lambda img: [{"rec_texts": ["Strike", " "], "rec_scores": [0.9, 0.1],
                                                    "rec_polys": [corners, corners]}])
for name, reader in (("Mac", onnx), ("Windows", paddle)):
    check(f"{name}: a line read from a picture enlarged twice",
          reader.read(np.zeros((100, 200, 3), np.uint8), scale=2.0), [ocr.Line("Strike", (10, 20, 100, 20), 0.9)])
onnx._ocr = lambda img: SimpleNamespace(txts=None, scores=None, boxes=None)
check("Mac: a picture without text", onnx.read(np.zeros((100, 200, 3), np.uint8)), [])

# The second look for single digits, with a stand-in recognizer that knows a digit by the color of its crop.
from stsbot.ocr_digits import add_numbers  # noqa: E402
from stsbot.screen import read_combat  # noqa: E402

fight = np.full((1440, 2560, 3), 40, np.uint8)
fight[1130:1170, 1080:1115] = (0, 255, 0)  # where the cost of a card named at (0.484, 0.808) is
texts = [ocr.Line("64/80", (230, 30, 140, 40), 1.0), ocr.Line("3/3", (150, 1160, 100, 50), 1.0),
         ocr.Line("Strike", (1190, 1148, 100, 30), 1.0)]
asked = []


def recognize(crops):
    asked.append(len(crops))
    return [("1", 0.99) if c.max(2).mean() > 128 else ("7", 0.5) for c in crops]


c = read_combat(add_numbers(recognize, fight, list(texts)), 2560, 1440)
check("a cost found by the second look goes to its card", [(k.name, k.cost) for k in c.hand], [("Strike", 1)])
c = read_combat(add_numbers(lambda crops: [("7", 0.5)] * len(crops), fight, list(texts)), 2560, 1440)
check("an unsure digit is left out", [k.cost for k in c.hand], [None])

# The shield: the narrow crop cuts 32 and reads a clean 2, surer than the wide one (run 16)
fight[985:1035, 440:520] = (0, 0, 255)
hp = ocr.Line("64/80", (570, 990, 140, 36), 1.0)


def shield(crops):
    return [("7", 0.5) if c.max(2).mean() < 200 else ("32", 0.95) if c.shape[1] > 45 else ("2", 0.999) for c in crops]


c = read_combat(add_numbers(shield, fight, [*texts, hp]), 2560, 1440)
check("both digits of the block", c.block, 32)

# The same picture's crops as the reader saw them on the Mac: (width, height) as shares, text, confidence
W2, H2 = 2560, 1440


def as_seen(*readings):
    def recognize(crops):
        out = []
        for c in crops:
            d, r = min((abs(c.shape[1] / W2 - w) + abs(c.shape[0] / H2 - h), (t, s)) for w, h, t, s in readings)
            out.append(r if d < 0.0016 and c.max(2).mean() > 200 else ("", 0.0))
        return out
    return read_combat(add_numbers(recognize, fight, [*texts, hp]), W2, H2).block


check("sure at one zoom, cut at another", as_seen((0.014, 0.026, "32", 1.0), (0.022, 0.026, "32", 0.999), (0.0129, 0.0238, "2", 1.0),
                                                  (0.0202, 0.0238, "32", 0.904), (0.0182, 0.0219, "2", 0.999)), 32)
check("a whole number less sure than its cut", as_seen((0.014, 0.026, "2", 1.0), (0.022, 0.026, "32", 0.904)), 32)
check("10, never quite sure", as_seen((0.014, 0.026, "5", 0.542), (0.022, 0.026, "1", 0.901), (0.0202, 0.0238, "10", 0.871)), 10)
check("one digit stays one digit", as_seen((0.014, 0.026, "8", 0.999), (0.022, 0.026, "8", 0.95), (0.0202, 0.0238, "18", 0.6)), 8)
c = read_combat(add_numbers(lambda crops: [("2", 0.999) if t == "2" else ("7", 0.5) for t, _ in shield(crops)], fight,
                            [*texts, hp, ocr.Line("32", (460, 995, 45, 30), 1.0)]), 2560, 1440)
check("a crop's 2 does not replace the whole picture's 32", c.block, 32)

# Crusher and Rocket (run 21): the picture is drawn at about 0.75, the shield 0.047 left of the middle of the bar
far = np.full((H2, W2, 3), 40, np.uint8)
far[998:1018, 1279 - 113:1279 + 113] = (0, 0, 200)
far[994:1022, 1279 - 135:1279 - 105] = (255, 255, 255)
seen = [*texts[:2], ocr.Line("64/80", (1279 - 50, 994, 100, 28), 1.0)]


def whole(crops):
    """Reads 28 only where the whole number is in the crop, with a dark edge on both sides."""
    out = []
    for c in crops:
        m = c.min(2) > 200
        ok = m.any() and not m[:, 0].any() and not m[:, -1].any() and m.any(0).sum() == 30
        out.append(("28", 0.99) if ok else ("", 0.0))
    return out


check("a shield in a picture drawn smaller", read_combat(add_numbers(whole, far, list(seen)), W2, H2).block, 28)
far = np.roll(far, 979 - 1008, axis=0)
crusher = [*texts[:2], ocr.Line("151/199", (440, 965, 110, 28), 1.0)]
check("also where the player's HP was not read", read_combat(add_numbers(whole, far, crusher), W2, H2).block, 28)
asked.clear()
check("no energy count: not a fight, no second look", (add_numbers(recognize, fight, texts[2:]), asked), (texts[2:], []))

from stsbot.screen import screen_kind  # noqa: E402

menu = [ocr.Line(t, (1200, 800 + 60 * i, 200, 40), 1.0)
        for i, t in enumerate(("Singleplayer", "Multiplayer", "Timeline", "Settings", "Quit"))]
check("the main menu of a new profile (no Compendium yet)", screen_kind(menu, 2560, 1440), "main_menu")

from stsbot import run as runmod  # noqa: E402

runmod.Run.save = lambda self: None  # keep the real run file out of this
r = runmod.Run()
r.new_run()
r.deck.cards[0].name += "+"  # upgraded by Neow on floor 1
notes = [r.see(runmod.TopBar(floor=f, deck_count=len(r.deck.cards))) for f in (10, 1, 2)]
check("floor 1 read as 10 right after the start does not look like another new run",
      (notes, r.floor, r.deck.cards[0].name[-1]), ([None] * 3, 2, "+"))

# ---------- finding the game and its picture on a Mac
mac = window._system
check("the names the game may go by", [mac.is_game_name(n) for n in ("SlayTheSpire2", "Slay the Spire 2")], [True] * 2)
check("other programs", [mac.is_game_name(n) for n in ("Slay the Spire", "SlayTheSpire2 Wiki - Safari", "", None)],
      [False] * 4)

DISPLAYS = [(0, 0, 2560, 1440), (2560, 0, 1512, 982)]
check("title bar left out (28 points)", mac.content_rect((100, 50, 1280, 748), DISPLAYS, 28), (100, 78, 1280, 720))
check("a taller title bar than the system says", mac.content_rect((100, 50, 1280, 752), DISPLAYS, 28),
      (100, 82, 1280, 720))
check("full screen: no title bar", mac.content_rect((0, 0, 2560, 1440), DISPLAYS, 28), (0, 0, 2560, 1440))
check("full screen on a screen that is not 16:9: black bars left out", mac.content_rect((2560, 0, 1512, 982), DISPLAYS, 28),
      (2560, 66, 1512, 850))
check("full screen below the menu bar's strip, black bars at the sides (as on the user's Mac)",
      mac.content_rect((0, 30, 1920, 1050), [(0, 0, 1920, 1080)], 32), (27, 30, 1867, 1050))
check("borderless 16:9: no title bar", mac.content_rect((10, 10, 1920, 1080), DISPLAYS, 28), (10, 10, 1920, 1080))
check("another shape: the system's title bar and the black bars left out",
      mac.content_rect((0, 40, 1200, 828), DISPLAYS, 28), (0, 130, 1200, 675))

retina = np.zeros((2880, 5120, 3), np.uint8)
check("a Retina picture is shrunk to the measured size", mac.fit_width(retina).shape, (1440, 2560, 3))
check("a smaller picture stays as it is", mac.fit_width(retina[:1440, :2560]).shape, (1440, 2560, 3))

# A button seen at a pixel of the 2x picture is pressed at the matching point: same fraction of the window.
win = window.GameWindow(1, "Slay the Spire 2", 100, 78, 1280, 720, pid=7)
px, py = 1920, 360  # in a 2560x1440 picture of this 1280x720-point window
check("picture pixel to mouse point", win.to_screen(px / 2560 * win.width, py / 1440 * win.height), (1060, 258))


def listed(pid, layer=0, alpha=1.0, size=(800, 600)):
    return {"kCGWindowOwnerPID": pid, "kCGWindowLayer": layer, "kCGWindowAlpha": alpha,
            "kCGWindowBounds": {"X": 0, "Y": 0, "Width": size[0], "Height": size[1]}}


check("menu bar, invisible and tiny windows do not count as in front",
      mac.top_app([listed(1, layer=25), listed(2, alpha=0), listed(3, size=(1, 1)), listed(7), listed(4)]), 7)
check("another window over the game", mac.top_app([listed(4), listed(7)]), 4)
check("no windows", mac.top_app([]), None)

# ---------- mouse and keys on a Mac, on a stand-in for Quartz that records the events
pointer, sent = [0, 0], []


class Quartz(types.ModuleType):
    def __getattr__(self, name):  # constants: their own name
        if name.startswith("kCG"):
            return name
        raise AttributeError(name)


Q = Quartz("Quartz")
Q.CGPreflightPostEventAccess = lambda: True
Q.CGEventCreate = lambda src: None
Q.CGEventGetLocation = lambda e: SimpleNamespace(x=pointer[0], y=pointer[1])
Q.CGEventCreateMouseEvent = lambda src, kind, pos, which: (kind, tuple(pos), which)
Q.CGEventCreateScrollWheelEvent = lambda src, unit, axes, n: ("wheel", n)
Q.CGEventCreateKeyboardEvent = lambda src, code, down: ("key", code, down)
Q.CGEventSetIntegerValueField = lambda *a: None


def post(tap, event):
    sent.append(event)
    if event[0].startswith("kCGEvent"):
        pointer[:] = event[1]


Q.CGEventPost = post
inputs._system.frameworks = lambda: (Q, None)
inputs.is_foreground = lambda w: True

inputs.click(win, 0.75, 0.25)
check("a click lands on the point", sent[-2:], [("kCGEventLeftMouseDown", (1060, 258), "kCGMouseButtonLeft"),
                                                ("kCGEventLeftMouseUp", (1060, 258), "kCGMouseButtonLeft")])
check("the way there is plain moves", {e[0] for e in sent[:-2]}, {"kCGEventMouseMoved"})

sent.clear()
inputs.polyline(win, [(0.1, 0.1), (0.2, 0.2), (0.3, 0.2)], step_time=0, right=True)
check("a pen stroke is a right drag", [e[0] for e in sent],
      ["kCGEventMouseMoved", "kCGEventRightMouseDown", "kCGEventRightMouseDragged", "kCGEventRightMouseDragged",
       "kCGEventRightMouseUp"])

sent.clear()
inputs.drag(win, (0.5, 0.9), (0.5, 0.4))
i = [e[0] for e in sent].index("kCGEventLeftMouseDown")
check("a card is dragged with the left button", {e[0] for e in sent[i + 1:-1]}, {"kCGEventLeftMouseDragged"})
check("and dropped at the end", sent[-1][:2], ("kCGEventLeftMouseUp", win.to_screen(640, 288)))

sent.clear()
inputs.wheel(win, -3)
inputs.key(win, "esc")
check("wheel down three notches, then Escape", sent, [("wheel", -1)] * 3 + [("key", 53, True), ("key", 53, False)])

inputs.is_foreground = lambda w: False
sent.clear()
try:
    inputs.click(win, 0.5, 0.5)
    check("a click with another window in front is refused", False, True)
except inputs.NotInFront:
    check("nothing is sent with another window in front", sent, [])

# ---------- health numbers
from stsbot.ocr import Ocr as RealOcr  # noqa: E402

o = RealOcr("onnx")
o._ocr = lambda img: SimpleNamespace(txts=("80%80", "50% more"), scores=(1, 1), boxes=([[0, 0], [9, 0], [9, 9], [0, 9]],) * 2)
check("80%80 is a health number, 50% more is not", [l.text for l in o.read(np.zeros((50, 50, 3), np.uint8))],
      ["80/80", "50% more"])

# ---------- waits that end on time although macOS stretches sleeps
from stsbot import pause as pausemod  # noqa: E402

clock = [0.0]


class LateClock:  # a sleep ends 0.2 s late, a look at the clock takes 0.1 ms
    @staticmethod
    def sleep(s):
        clock[0] += s + 0.2

    @staticmethod
    def perf_counter():
        clock[0] += 0.0001
        return clock[0]


real_time, late, took = pausemod.time, pausemod.LATE, []
pausemod.time, pausemod.LATE = LateClock, 0.22
for want in (0.001, 0.015, 0.3, 1.5):
    t0 = clock[0]
    pausemod.pause(want)
    took.append(clock[0] - t0 - want)
pausemod.time, pausemod.LATE = real_time, late
check("waits last as long as asked", [0 <= t < 0.002 for t in took], [True] * 4)

# ---------- a full-screen game sliding in from the side
from stsbot import window as windowmod  # noqa: E402

slide = [windowmod.GameWindow(1, "g", x, 30, 1867, 1050) for x in (1496, 603, 27, 27, 27)]
real_find, real_pause = windowmod.find_game, windowmod.pause
windowmod.find_game, windowmod.pause = lambda: slide.pop(0), lambda s: None
check("the place is taken once the window holds still", windowmod.find_settled().left, 27)
windowmod.find_game, windowmod.pause = real_find, real_pause

# ---------- finding the bot's own process
from stsbot.procs import is_bot  # noqa: E402

PY = "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python"
check("the playing bot", is_bot([PY, "-u", "-m", "stsbot", "--play", "--still", "5.0"], playing=True), True)
check("advise mode is a bot, not a playing one", [is_bot([PY, "-m", "stsbot"], p) for p in (False, True)], [True, False])
check("the dashboard, a folder called stsbot, no command line",
      [is_bot(c) for c in ([PY, "-m", "stsbot.dashboard"], ["vim", "/Users/me/stsbot/README.md"], [], None)], [False] * 4)

print(f"test_platform: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
