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
import stsbot.ocr_apple as ocr_apple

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
    check("Mac: text is read by Apple's Vision", ocr.Ocr().device, "apple")
    sys.platform = "win32"
    check("Windows: text is read on the GPU", ocr.Ocr().device, "gpu:0")
finally:
    sys.platform = real_platform
check("Vision's box, from the bottom left, as pixels from the top left",
      ocr_apple.pixel_box(0.25, 0.75, 0.5, 0.125, 2560, 1440), (640, 180, 1280, 180))
check("a chosen device is kept", ocr.Ocr(device="gpu:1").device, "gpu:1")

# A stand-in for Vision that, like it, misses small things: it "reads" colored blocks at least 30 pixels high.
COLORS = {"Strike": (0, 0, 255), "3/3": (0, 255, 0), "64/80": (255, 0, 0)}


def fake_vision(img):
    out = []
    for text, bgr in COLORS.items():
        ys, xs = np.nonzero((np.abs(img.astype(int) - bgr) < 60).all(axis=2))
        if len(ys) and ys.max() - ys.min() >= 29:
            out.append(ocr.Line(text, (int(xs.min()), int(ys.min()), int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1), 1.0))
    return out


ocr_apple.vision = fake_vision
page = np.zeros((1440, 2560, 3), np.uint8)
page[1000:1020, 1500:1600] = COLORS["Strike"]  # too small for one look at the whole screen
page[30:70, 200:300] = COLORS["64/80"]  # big enough, so found by both looks
got = {l.text: l.box for l in ocr_apple.tiled(page)}
check("small text is found in the enlarged tiles, big text once", sorted(got), ["64/80", "Strike"])
check("at its place on the whole screen", max(abs(a - b) for a, b in zip(got["Strike"], (1500, 1000, 100, 20))) <= 1, True)

hand = [ocr.Line("3/3", (150, 1160, 100, 50), 1.0), ocr.Line("Strike", (1230, 1200, 100, 30), 1.0),
        ocr.Line("Bash", (1530, 1210, 60, 30), 1.0)]
ocr_apple.read_one = lambda c: ""
ocr_apple.read_row = lambda cells: "12"
from stsbot.screen import read_combat  # noqa: E402
top = ocr.Line("64/80", (230, 30, 140, 40), 1.0)
c = read_combat([top] + ocr_apple.fight_digits(page, hand), 2560, 1440)
check("costs from the digit row go to their cards", [(k.name, k.cost) for k in c.hand], [("Strike", 1), ("Bash", 2)])
ocr_apple.read_row = lambda cells: None
c = read_combat([top] + ocr_apple.fight_digits(page, hand), 2560, 1440)
check("costs that cannot be read stay unknown", [k.cost for k in c.hand], [None, None])
check("no energy orb: not a fight, nothing added", ocr_apple.fight_digits(page, hand[1:]), hand[1:])
check("junk at a health bar's ends", ocr_apple.BAR.fullmatch("\u201464/80=")[1], "64/80")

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
check("full screen on a screen that is not 16:9", mac.content_rect((2560, 0, 1512, 982), DISPLAYS, 28),
      (2560, 0, 1512, 982))
check("borderless 16:9: no title bar", mac.content_rect((10, 10, 1920, 1080), DISPLAYS, 28), (10, 10, 1920, 1080))
check("another shape: the system's title bar", mac.content_rect((0, 40, 1200, 828), DISPLAYS, 28), (0, 68, 1200, 800))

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

# ---------- finding the bot's own process
from stsbot.procs import is_bot  # noqa: E402

PY = "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python"
check("the playing bot", is_bot([PY, "-u", "-m", "stsbot", "--play", "--still", "5.0"], playing=True), True)
check("advise mode is a bot, not a playing one", [is_bot([PY, "-m", "stsbot"], p) for p in (False, True)], [True, False])
check("the dashboard, a folder called stsbot, no command line",
      [is_bot(c) for c in ([PY, "-m", "stsbot.dashboard"], ["vim", "/Users/me/stsbot/README.md"], [], None)], [False] * 4)

print(f"test_platform: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
