"""Read the whole act map by scrolling it, and draw on it (the user's route planning, 2026-11-04).

The act map is about three screens tall. It scrolls in steady steps (3 wheel notches = 0.222 of the
window height, measured at 2562x1440), so the screen is read from the bottom up, one step at a time, and
the step is checked against the picture itself (phase correlation). Every room is placed in map
coordinates: its y on screen plus how far the map was scrolled, in window heights (bigger = higher up).
Rooms seen on two screens are merged; paths between rooms are read on a screen where both are visible.

Nothing scrolls to the bottom first (user's request, 2026-11-13): reading starts from the view the game
shows (the player's position) and goes up; map coordinates are relative to that view. Where the map is
scrolled at any moment is worked out by matching the rooms on screen against the rooms already read
(view_offset), so a short last step at the top of the map does not throw positions off.

The whole map is read once per act. A new plan later in the act takes that reading and looks only at the screen
that is open (from_saved): reading again scrolled up and down for up to 50 seconds after every elite (2026-12-29).

Drawing uses the map pen (right-drag), which draws red in single player. Only the part of the route on screen is
drawn; the line grows as the player walks up, so drawing never scrolls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from .pause import pause
from .mapread import Room, find_rooms, path_dots, ring

NOTCHES = 3  # wheel notches per step
STEP = 0.2222  # window heights the map moves per step (measured; checked on every step)
VIEW_Y0, VIEW_Y1 = 0.10, 0.90  # where rooms are trusted on screen (top bar and bottom tools left out)
MAX_STEPS = 16
ROW_GAP = 0.05  # rooms in one row sit within this of each other (window heights)
CLEAR_BUTTON = (0.1148, 0.9306)  # the broom: "Clear Drawings"
MAP_CENTER = (0.5, 0.5)
BOSS_X = 0.49  # the boss is drawn above the middle of the map
BOSS_ABOVE = 0.264  # how far above the top row of rooms (window heights, measured at 2560x1440)


@dataclass
class FullMap:
    rooms: list[Room]  # y is in map coordinates: screen y minus the scroll (bottom of the act ~0.7)
    rows: list[list[int]]  # bottom row first
    offsets: list[float] = field(default_factory=list)  # scroll of each screen read (window heights)

    def screen_y(self, i: int, scroll: float) -> float:
        """Where room i is on screen when the map is scrolled up by `scroll` window heights."""
        return self.rooms[i].y + scroll


def _gray_band(img: np.ndarray) -> np.ndarray:
    H, W = img.shape[:2]
    return cv2.cvtColor(img[int(0.1 * H):int(0.95 * H), int(0.2 * W):int(0.8 * W)],
                        cv2.COLOR_BGR2GRAY).astype(np.float32)


def same_view(a: np.ndarray, b: np.ndarray) -> bool:
    """The picture did not move (the top or bottom of the map was reached)."""
    return float(np.mean(cv2.absdiff(_gray_band(a), _gray_band(b)))) < 1.5


def measured_shift(prev: np.ndarray, cur: np.ndarray) -> float:
    """How far the picture moved down between two screens, in window heights (0 = it did not move)."""
    a, b = _gray_band(prev), _gray_band(cur)
    (_, dy), _ = cv2.phaseCorrelate(a, b)
    return dy / prev.shape[0]


def capture(win, inputs, grab, settle: float = 0.6, moved=None) -> tuple[list[np.ndarray], list[float]]:
    """Read screens from the current view going up until the map stops moving (rooms below the player do
    not matter for planning). Returns the screens and their scroll offsets in window heights (0 = the view
    it started from). Scrolls back down the same number of steps afterwards."""
    inputs.move(win, *MAP_CENTER)
    if moved:
        moved()
    pause(0.15)
    frames, offsets = [grab(win)], [0.0]
    for _ in range(MAX_STEPS):
        inputs.wheel(win, NOTCHES)
        pause(settle)
        img = grab(win)
        # The top of the map: the picture did not change at all. (Phase correlation alone once read a
        # real step as no movement on a mid-act map and stopped 5 rows short.)
        a, b = _gray_band(frames[-1]), _gray_band(img)
        if float(np.mean(cv2.absdiff(a, b))) < 1.5:
            break
        shift = measured_shift(frames[-1], img)
        if abs(shift - STEP) > 0.03:
            shift = STEP  # a poor correlation (big plain areas): the known step is safer
        frames.append(img)
        offsets.append(offsets[-1] + shift)
    scroll_by(win, inputs, -len(frames), settle, moved)  # back to about where it started
    return frames, offsets


def build(frames: list[np.ndarray], offsets: list[float], min_path: float = 0.3) -> FullMap:
    """Rooms and paths from the screens, merged in map coordinates."""
    rooms: list[Room] = []
    seen_in: list[list[tuple[int, Room]]] = []  # per room: (frame, the room as found on that frame)
    for f, (img, off) in enumerate(zip(frames, offsets)):
        H, W = img.shape[:2]
        for r in find_rooms(img):
            if not (VIEW_Y0 < r.y < VIEW_Y1):
                continue
            my = r.y - off
            match = next((k for k, q in enumerate(rooms) if q.kind == r.kind and abs(q.x - r.x) < 0.02
                          and abs(q.y - my) < 0.025), None)
            if match is None:
                r.visited = ring(img, r.x, r.y) > 0.5
                r.reachable = not r.visited and r.dark > 0.3
                rooms.append(Room(r.kind, r.x, my, r.score, r.dark, r.reachable, r.visited))
                seen_in.append([(f, r)])
            else:
                r.visited = rooms[match].visited
                seen_in[match].append((f, r))
    rows = rows_of(rooms)
    # Paths between neighbouring rows, read on a screen showing both rooms.
    for lo, hi in zip(rows, rows[1:]):
        for i in lo:
            for j in hi:
                if abs(rooms[i].x - rooms[j].x) > 0.2:
                    continue
                frames_i = {f: r for f, r in seen_in[i]}
                both = [(f, frames_i[f], r) for f, r in seen_in[j] if f in frames_i]
                if any(path_dots(frames[f], a, b) >= min_path for f, a, b in both):
                    rooms[i].up.append(j)
    return FullMap(rooms, rows, list(offsets))


def rows_of(rooms: list[Room]) -> list[list[int]]:
    """Rooms within ROW_GAP of each other in map y, bottom row first (largest y first)."""
    order = sorted(range(len(rooms)), key=lambda i: -rooms[i].y)
    rows: list[list[int]] = []
    for i in order:
        if rows and abs(rooms[rows[-1][0]].y - rooms[i].y) < ROW_GAP:
            rows[-1].append(i)
        else:
            rows.append([i])
    return rows


def to_save(fm: FullMap) -> list[list]:
    """The map as it is kept in the run's file: [kind, x, y, rooms above it that a path leads to]."""
    return [[r.kind, r.x, r.y, list(r.up)] for r in fm.rooms]


def from_saved(saved: list, here: list[Room], off: float | None) -> FullMap | None:
    """The act's map as it was read before, with what the open screen (its rooms, and how far it is scrolled) shows as
    visited and reachable now. None if it has no paths (saved by an older version) or does not fit the screen."""
    if off is None or not saved or any(len(q) < 4 for q in saved):
        return None
    fm = FullMap([Room(k, x, y, 1.0, up=list(up)) for k, x, y, up in saved], [])
    fm.rows = rows_of(fm.rooms)
    seen = [r for r in here if VIEW_Y0 < r.y < VIEW_Y1]
    fits = 0
    for r in seen:  # by place alone: a visited ? room may be drawn as what it was
        q = next((q for q in fm.rooms if abs(q.x - r.x) < 0.025 and abs(q.y + off - r.y) < 0.04), None)
        if q is not None:
            fits += 1
            q.visited, q.reachable = r.visited, r.reachable
    return fm if fits >= 2 and fits >= 0.7 * len(seen) else None


def steps_to(y: float) -> int:
    """Scroll steps that bring a room from this height on screen into view: positive up the map, negative down."""
    if y < 0.2:
        return int(np.ceil((0.2 - y) / STEP))
    if y > 0.97:
        return -int(np.ceil((y - VIEW_Y1) / STEP))
    return 0


def to_bottom(win, inputs, grab, moved=None):
    """To the bottom of the map. One step first: a fresh map mostly opens there, and then nothing moves."""
    before = grab(win)
    scroll_by(win, inputs, -1, moved=moved)
    if not same_view(before, grab(win)):
        scroll_by(win, inputs, -MAX_STEPS, moved=moved)


def scroll_by(win, inputs, steps: int, settle: float = 0.5, moved=None):
    """Scroll from where the map is now: positive steps go up the map, negative down. `moved` is called
    after the pointer moves (the bot records where it left the mouse, so its own moves are not taken for
    the user's)."""
    if not steps:
        return
    inputs.move(win, *MAP_CENTER)
    if moved:
        moved()
    pause(0.1)
    inputs.wheel(win, NOTCHES * steps)
    pause(settle)


def view_offset(img: np.ndarray, known: list[tuple[str, float, float]]) -> float | None:
    """How far the map is scrolled up from the view the known rooms were read in (window heights), found
    by matching the rooms on screen to known (kind, x, map y) rooms. None if nothing matches."""
    seen = [r for r in find_rooms(img) if VIEW_Y0 < r.y < VIEW_Y1]
    cands = [r.y - my for r in seen for k, mx, my in known if k == r.kind and abs(mx - r.x) < 0.02]
    if not cands:
        return None
    best = max(cands, key=lambda d: sum(abs(d - e) < 0.015 for e in cands))
    support = [e for e in cands if abs(best - e) < 0.015]
    if len(support) < min(2, len(seen)):
        return None
    return float(np.median(support))


def draw_route(win, inputs, pts: list[tuple[float, float]], off: float, guard=None, after_stroke=None,
               clear: bool = True, step_time: float = 0.012) -> int:
    """Draw a red line through these points (map coordinates, bottom to top) as far as they are on screen, with the
    map scrolled by `off`. Never scrolls. Returns the number of segments drawn."""
    if clear:
        inputs.click(win, *CLEAR_BUTTON)  # old route lines (and pictures) go
        if after_stroke:
            after_stroke()
        pause(0.4)
    drawn = 0
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        sa, sb = ay + off, by + off
        if sb < VIEW_Y0 or sb > 0.97:
            break
        if sa > 0.97:  # the start fell off the bottom: begin the segment at the screen edge
            t = (sa - 0.97) / max(1e-6, sa - sb)
            ax, sa = ax + (bx - ax) * t, 0.97
        if guard:
            guard()
        n = max(8, int(abs(sb - sa) * 60 + abs(bx - ax) * 60))
        line = [(ax + (bx - ax) * k / n, sa + (sb - sa) * k / n) for k in range(n + 1)]
        inputs.polyline(win, line, step_time=step_time, right=True)
        if after_stroke:
            after_stroke()
        drawn += 1
    return drawn


def team_mark(base: np.ndarray, img: np.ndarray, fx: float, fy: float,
              r_in: float = 0.018, r_out: float = 0.05) -> int:
    """Colourful pixels that appeared in a ring around a room since `base` was taken (a teammate's vote
    marker or a line they drew to it). The room icon itself (inside r_in) pulses, so it is left out;
    the parchment and faded icons are dull, so only saturated changes count."""
    H, W = img.shape[:2]
    cx, cy, ro = int(fx * W), int(fy * H), int(r_out * W)
    x0, x1, y0, y1 = max(0, cx - ro), min(W, cx + ro), max(0, cy - ro), min(H, cy + ro)
    a, b = base[y0:y1, x0:x1], img[y0:y1, x0:x1]
    if a.size == 0:
        return 0
    diff = cv2.absdiff(a, b).max(axis=2) > 40
    sat = cv2.cvtColor(b, cv2.COLOR_BGR2HSV)[..., 1] > 90
    yy, xx = np.mgrid[y0:y1, x0:x1]
    d = np.hypot(xx - cx, yy - cy)
    ring = (d > r_in * W) & (d < ro)
    return int((diff & sat & ring).sum())
