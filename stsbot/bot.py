"""The bot loop: read the screen, plan, then advise (print) or play (mouse and keyboard).

    python -m stsbot              # advise only: prints the best plays, never touches the game
    python -m stsbot --play       # plays combat turns itself
    python -m stsbot --play --turns 3

Stops by itself when you move the mouse, when the game is not the window in front, or on Ctrl+C.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import threading
import time
from pathlib import Path

import difflib
from collections import Counter

import cv2
import numpy as np

from . import inputs
from . import now as doing
from .ahead import Ahead
from .shadow import Shadow
from .cards import Effects, doubled_digit, effects_for, fill_from_known
from .cardtext import derive
from .ocr import Ocr
from .draft import choose, too_thin
from .mapdraw import IMAGES, draw_on_map, pick_picture
from .mapread import ANCIENT, ancient_point, find_rooms, boss_point, read_map
from . import pause as waits
from .pause import pause
from .planner import Action, describe, hp_cost, plan_turn
from .potions import (belt_slots, belt_visible, choose_potion, filled_slots, from_tooltip, make_potion, slot_x,
                      spend_reason, weakest_to_replace)
from . import potions as pots
from . import context as cx
from . import llm
from .review import learned_rules, review_last_run
from .mapfull import team_mark
from .ding import ding
from .devshots import ShopCapture
from . import giant, ideas, livelog, lookahead, solo, unstick
from . import runlog
from .foresee import Foresight, Seen
from .relicrules import rules as relic_rules
from .runlog import VERSION
from .treasure import closed_chest, find_relics
from .turnwatch import TurnWatch
from .brain import (FOE_CURSES, committed_build, decide_deck_select, decide_event, decide_pile_pick, decide_relic, decide_shop,
                    decide_upgrade)
from . import shop as sh
from . import shopread
from .cards import is_minus, parse
from . import mapfull, pathplan as pp
from .route import deck_power
from .brain import (FightChoice, PotionStep, compared, decide_fight, decide_pick, decide_swap, match_potion, moved_target, next_queued,
                    potion_target, simulator_choice, simulator_sure)
from .builds import deck_builds
from .handpick import discard_pick, free_pick, read_prompt, top_pick, upgrade_pick
from .deckview import DECK_ICON, clean_name, merge_pages, misread, page_names, preview_names, same_card, settle_name
from .campfire import (CONFIRM, SMITH_FIRST, best_removal, best_upgrade, campfire_options, read_grid,
                       should_rest, upgrade_order)
from .events import CARD_GIVEN, CURSE_GIVEN, QUESTS, best_option, option_hp_cost, read_options
from .ocr import Line
from .route import RunInfo, choose_room
from .run import Run, read_top_bar
from .screen import (DIGITS, FRAC, INTENT, Card, Combat, Enemy, Offer, assign_intents, join_text, parse_intent_tooltip,
                     last_row, read_card_choice, read_combat, screen_kind, settle_slots, without_campfire)
from .status import NOT_FOES, StatusBook, icon_center, name_from_tooltip, red_icon
from .window import GameWindow, bring_to_front, find_game, find_settled, grab, is_foreground

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
END_TURN = (0.892, 0.825)
IN_HAND = re.compile(r"(choose|select)\s*a\s*card\s*to\s*(put|add)\s*in(to)?\s*your\s*hand", re.I)  # Seeker Strike, at the bottom
MOST_ENDS = 6  # clicks on it in one turn, then the bot is stuck
LOOT_PROCEED = (0.89, 0.76)
CHOICE_SKIP = (0.5, 0.85)
CHAR_CONFIRM = (0.955, 0.72)  # the check mark on the character screen
IRONCLAD_PORTRAIT = (0.347, 0.875)
NEOW_REGION = (0.24, 0.8, 0.68, 0.97)
EVENT_REGION = (0.47, 0.92, 0.53, 0.95)  # event option boxes, right half
LOW_EVENT = (0.03, 0.47, 0.7, 0.93)  # some events have no title, and their boxes are at the bottom left (a glowing key)
GAME_OVER_BUTTONS = ("continue", "main menu", "return", "proceed", "done", "ok", "menu")
MAPPING_MODES = ("plan", "random", "teammates", "off")
# Debuff stacks above these are misreads of the small stack number (seen: "Vulnerable 79").
STATUS_CAP = {"Vulnerable": 12, "Weak": 12, "Frail": 12, "Slippery": 15, "No Draw": 5, "Entangled": 5}
RELIC_X0, RELIC_DX, RELIC_Y, RELIC_MAX = 0.0235, 0.0352, 0.107, 20  # the relic bar (measured at 2560x1440)
UNSTICK_TRIES = 6  # LLM attempts per stuck spell (choosing two cards and confirming takes three)
STUCK_SECS = 90.0  # the same screen this long while playing: ding, and ask the LLM what to press
REWARD_KINDS = ("loot", "card_choice", "campfire", "upgrade_select", "remove_select",
                "unknown")  # a step here acts at once, and an unknown screen needs one
UNKNOWN_SECS = 12.0  # the same for a screen the bot has no step for: nothing else will move it on
TEAM_WAIT = 15.0  # seconds to wait for a teammate's vote on the map
TEAM_MIN = 120  # changed colourful pixels around a room that count as a vote mark
NEAR_DEATH = 10  # HP left after the enemies' attacks at which ending the turn is thought over once more
SAME_STRIP = 40  # of 255: status icons whose pixels all changed less than this since the last look are the same
LAST_FLOOR = 48  # the boss of act 3
REST = (0.5, 0.3)  # where the pointer waits, away from cards and tooltips
# Player statuses that change the numbers printed on cards (others, like Flame Barrier, do not).
TEXT_STATUSES = {"Strength", "Weak", "Frail", "Dexterity", "Vigor", "?"}
MANY_CARDS = re.compile(r"\b(remove|transform|enchant|upgrade|choose|duplicate)\s+(up to\s+)?([2-9]|\d\d)\s+(?!random)[^.]*\bcards\b",
                        re.I)
CHEST_RELIC = (0.5, 0.42)  # a single relic above an open chest
KIND_WORDS = {"attack": "Attack", "skill": "Skill", "power": "Power", "curse": "Curse", "status": "Status", "quest": "Quest"}


STATE_FILE = ROOT / "data" / "bot_state.json"


def set_state(state: str, why: str = "") -> None:
    """What the bot is doing right now, for the dashboard's status badge: playing, paused (and why), stopped."""
    try:
        STATE_FILE.parent.mkdir(exist_ok=True)
        STATE_FILE.write_text(json.dumps({"state": state, "why": why, "since": time.strftime("%H:%M:%S")}),
                              encoding="utf-8")
    except OSError:
        pass


def known_ending(words: list[str]) -> str:
    """The monster's name among the words read under its bar ("ttacks any Bowlbug (Rock) ecomes"): the longest piece
    that is exactly a name in the monster list, else the longest that is close to one ("(Rock)" alone is close to
    Rocket), else the last two words."""
    n = len(words)
    pieces = [" ".join(words[a:a + size]) for size in range(n, 0, -1) for a in range(n - size, -1, -1)]
    return (next((p for p in pieces if cx.is_monster(p)), None) or next((p for p in pieces if cx.monster(p)), None)
            or " ".join(words[-2:]))


BOSS_HP = 240  # no elite or normal enemy has as much
ANY_NUMBER = re.compile(r"choose\s*any\s*number\s*of\s*cards?\s*to", re.I)
DECK_COUNT = 0.912, 0.968, 0.0, 0.085  # around the deck icon; its number stands at 0.939, 0.057
DECK_COUNT_SCALES = 2.0, 3.0
COPY = re.compile(r"(?:choose|select)\s*(?:a|1)\s*cards?\s*to\s*(?:copy|duplicate)", re.I)


def ancient_offers(lines, W, H) -> list:
    """The relics an Ancient offers, as options (title, text, x, y): at least two titles that the relic list
    knows as something an Ancient offers. [] on any other screen."""
    out = []
    for o in read_options(lines, W, H, NEOW_REGION):
        known = cx.relic(o.title) if cx.available() else None
        if known and known.get("offered_by"):
            o.title, o.text = known["name"], " ".join((known.get("text") or o.text).split())
            out.append(o)
    return out if len(out) > 1 else []


def looks_like_event(lines, W, H) -> bool:
    """An event screen has its title top right and no health bars. (A card tooltip in a fight once looked
    like event options: "Unplayable. At the end of your turn ...".)"""
    for l in lines:
        fy = l.center[1] / H
        if FRAC.match(l.text.strip()) and 0.55 < fy < 0.8:
            return False  # a health bar: this is a fight
    return any(0.5 < l.center[0] / W < 0.9 and 0.17 < l.center[1] / H < 0.29 and re.search(r"[A-Za-z]{3}", l.text)
               for l in lines)


def low_event(lines, W, H) -> str:
    """The story of an event without a title, whose options are at the bottom left; "" if this is none."""
    at = [(l, l.center[0] / W, l.center[1] / H) for l in lines]
    if any(FRAC.match(l.text.strip()) and 0.55 < fy < 0.8 for l, fx, fy in at) or len(read_options(lines, W, H, LOW_EVENT)) < 2:
        return ""
    story = join_text([l for l, fx, fy in at if 0.25 < fx < 0.75 and 0.1 < fy < 0.6], H)
    return story if len(story) >= 40 else ""


def low_proceed(lines, W, H) -> bool:
    return any(l.text.strip().lower() == "proceed" and l.center[0] / W < LOW_EVENT[1] and l.center[1] / H > LOW_EVENT[2]
               for l in lines)


def many_prompt(lines, H) -> tuple[str, int, str] | None:
    """(prompt, how many, what for) of a "Choose 2 cards to Remove." screen."""
    for l in lines:
        m = re.search(r"choose\s*(\d+)\s*(?:\w+\s+){0,2}cards\s*to\s*(\w+)", l.text, re.I) if l.center[1] / H > 0.9 else None
        if m and int(m.group(1)) > 1:
            return l.text, int(m.group(1)), m.group(2).lower()
    return None


class UserTookOver(Exception):
    pass


class Stuck(Exception):
    """Something the bot cannot get past by itself; it stops so the user can look."""


def lost_digit(tooltip: int, number: int) -> bool:
    """Whether the tooltip's number is the one on the screen without its first digit."""
    return 0 < tooltip < number and str(number).endswith(str(tooltip))


def around_intent(nx: float, ny: float) -> tuple[float, float, float, float]:
    """Where the tooltip of an intent number is, on both sides of it. At the left edge (Crusher) it is wide and low."""
    return (nx - 0.3, nx + 0.3, ny - 0.15, ny + 0.2) if nx > 0.35 else (nx - 0.3, nx + 0.37, ny - 0.15, ny + 0.26)


def strip_region(x: float) -> tuple[float, float, float, float]:
    """Where the status icons under the health bar at x are."""
    return max(0, x - 0.1), min(1, x + 0.1), 0.71 if x > 0.21 else 0.69, 0.77


def far_left(x: float, others=()) -> tuple[float, float, float, float] | None:
    """Where the first icons of a big enemy are: they start at the left end of its bar, which is up to 0.29 wide, and none of
    the Waterfall Giant's was read for a whole fight (run 18). others: where the others stand; None if one is too near. A
    crop of the usual size: in one wider crop the reader lost 13 single digits on 205 saved bars."""
    if not others or x < 0.21 or any(o <= x and x - o <= 0.26 for o in others):
        return None
    return x - 0.18, x + 0.02, 0.71, 0.77


def long_row(x: float, bar_y: float, enemies=()) -> tuple[float, float, float, float]:
    """Where the player's icons are once there are many: they start under the left end of the bar and go far past its
    right end, but not under an enemy's bar. The player's bar can be lower than usual (the Queen: 0.733). The crop ends above
    the costs of the cards in hand."""
    return max(0, x - 0.06), max(x + 0.1, min([x + 0.19, 1] + [e.x - 0.1 for e in enemies if e.x > x])), bar_y + 0.02, bar_y + 0.06


def offered_name(name: str) -> str:
    """The card's name on a reward as the deck is to keep it: "Pommel Striket" is Pommel Strike+ (run 17)."""
    clean = clean_name(name)
    if clean == "Unknown card":
        return name
    return cx.proper_name(clean) if cx.available() else clean


def usable_text(name: str, kind: str, text: str) -> str:
    """The text read on a reward, or the card file's if nothing of it was understood: Forgotten Ritual was read as "Gain
    Exhaust." and left out of every fight of that run (2026-12-29)."""
    known = cx.card(name) if cx.available() else None
    file = (known or {}).get("text_upgraded" if name.endswith("+") else "text") or ""
    return file if file and not parse(text, kind).known and parse(file, kind).known else text


def read_packs(lines, W: int, H: int) -> list:
    """The packs on a "Choose a Pack" screen as (x, y, names): the front card shows its kind; the names of those behind it
    stand a little higher and further right."""
    if not any(re.search(r"choose\s*a\s*pack", l.text, re.I) for l in lines):
        return []
    at = [(l.text.strip(), l.center[0] / W, l.center[1] / H) for l in lines]
    fronts = sorted((x, y) for t, x, y in at if t.lower() in ("attack", "skill", "power"))
    packs = [(x, y - 0.06, [t for t, tx, ty in at if y - 0.24 < ty < y - 0.12 and -0.03 < tx - x < 0.08
                            and re.search(r"[A-Za-z]{3}", t)]) for x, y in fronts]
    return [p for p in packs if p[2]]


def pack_opened(lines, W: int, H: int) -> bool:
    """An opened pack: three whole cards side by side without any title; a check mark and a back arrow have no text."""
    kinds = sorted(l.center[0] / W for l in lines if l.text.strip().lower() in ("attack", "skill", "power")
                   and 0.54 < l.center[1] / H < 0.6)
    return (len(kinds) == 3 and all(abs(a - b) < 0.02 for a, b in zip(kinds, (0.291, 0.499, 0.707)))
            and not any(re.search(r"choose|skip|loot|proceed", l.text, re.I) for l in lines))


def intents_region(enemies) -> tuple[float, float, float, float]:
    """The part of the screen where the enemies' intent numbers can be. A tighter one was faster, but the reader then lost
    numbers it had read before (14, 23, 6x3): it scales a small picture differently."""
    return max(0, min([0.45] + [e.x - 0.12 for e in enemies])), 1.0, 0.12, 0.665


SHIELD = re.compile(r"fensive|\bto\s*(?:gain\s*)?Block\b", re.I)
IDLE = re.compile(r"doing\s*nothing|sleeping|stunned", re.I)
WITH_SHIELD = 4  # smaller numbers beside a shield may count status cards
ROW_ABOVE = 0.07  # a room this much higher on the map is in the next row: rows are 0.13 apart, rooms of one row up to 0.044 (run 23)
COMMON = {"Strength", "Artifact", "Plating", "Thorns", "Intangible", "Weak", "Vulnerable"}  # any enemy may come by these
BOSS_DX = 0.028  # the boss's picture is this far right of the floor number (measured on the Mac at 1867x1050)


def changes_intents(c: Combat, e: Effects | None, target: int | None) -> bool:
    """May the enemies' numbers be others after this card?"""
    on = {s for x in c.enemies if x.hp > 0 for s in x.statuses}
    return (e is None or not e.known or bool(e.vulnerable or e.weak or e.enemy_strength or e.saps)
            or target is not None and "Back Attack" in on or e.kind == "Skill" and "Vital Spark" in on)  # Tainted


def boss_name(text: str, act: int) -> str:
    """The boss named in a tooltip, "" if none. A boss of several enemies is known by its strongest one."""
    names = sorted(cx.bosses(), key=lambda n: (n not in cx.bosses(act), -len(n)))
    low = text.lower()
    found = next((n for n in names if n.lower() in low), None)
    if found is None and re.search(r"\bkin\b", low):
        found = "Kin Priest"
    if found is None:
        for n in names:
            k = len(n.split())
            words = text.split()
            if any(difflib.SequenceMatcher(None, " ".join(words[i:i + k]).lower(), n.lower()).ratio() > 0.85
                   for i in range(len(words) - k + 1)):
                return n
    return found or ""


def looks_like_relic(tooltip: str) -> bool:
    """A name and a description, not the scraps of the map behind an empty place ("B", "3 Legend")."""
    return len(re.findall(r"[A-Za-z]{2,}", tooltip)) >= 4 and "legend" not in tooltip.lower()


def came_back(before: Combat | None, at_end: tuple | None, c: Combat) -> bool:
    """Whether the player died in the enemies' turn and stands again, with half the HP at most: more HP than when the turn was
    ended, or an attack that would have killed. (Run 3 of 2026-12-29: 1 HP, then 36 of 87, and Qwen4 counted on Lizard Tail
    in every later fight.)"""
    if before is None or not at_end or before.turn != c.turn - 1 or not c.max_hp or not 0 < c.hp <= c.max_hp / 2 + 1:
        return False
    hp, block = at_end[1], at_end[2]
    return c.hp >= hp + 0.15 * c.max_hp or c.hp > hp and before.coming - block >= hp + 3


MANY_FORMS = {"Mad Science"}  # an event makes it an Attack, a Skill or a Power; the card file has one of them


def other_cards_text(name: str, kind: str, text: str) -> tuple[str, str] | None:
    """The card's (kind, text) from the card file if what was read cannot be its own: another card's text lay over Anger, which
    then seemed to need no target and was dropped where nothing takes it, again and again (2026-12-29)."""
    known = cx.card(name) if text and cx.available() and cx.proper_name(name) == name else None
    own = (known or {}).get("text_upgraded" if name.endswith("+") else "text") or ""
    if not own or name.rstrip("+") in MANY_FORMS:
        return None
    own_kind = str(known.get("type", "")).title()
    plain = [re.sub(r"[^a-z ]", "", t.lower()) for t in (own, text)]
    fits = kind in ("", own_kind) and parse(own, own_kind).needs_target == parse(text, kind).needs_target
    if fits or difflib.SequenceMatcher(None, *plain).ratio() >= 0.7:
        return None
    return own_kind, own


def must_first(c: Combat) -> int | None:
    """The curse Enthralled (Blood-Soaked Rose): "If this is in your Hand, it must be played before other cards." The game takes no
    other card until it is gone. Its place in hand if there is energy for it, else None and nothing else counts as playable.
    With Runic Pyramid it stayed in hand, and the bot lost four turns clicking cards that could not be played (2026-12-29)."""
    at = next((i for i, h in enumerate(c.hand) if h.name.rstrip("+") == "Enthralled"), None)
    if at is None:
        return None
    if (2 if c.hand[at].cost is None else c.hand[at].cost) <= c.energy:
        return at
    for h in c.hand:
        if h.effects is not None:
            h.effects.unplayable = True
    return None


def button(lines: list[Line], word: str, W: int, H: int) -> tuple[float, float] | None:
    """Where a button below the offered cards is. Driftwood puts Reroll beside Skip, and a click between them did nothing."""
    b = next((l for l in lines if l.text.strip().lower() == word and l.center[1] > 0.7 * H), None)
    return (b.center[0] / W, b.center[1] / H) if b else None


def last_words(lines: list[Line], W: int, H: int) -> Line | None:
    """The scene with the Architect after the last boss has no title, only a bubble and one long button at the lower left:
    "Threaten", then "Continue" (first won run that stood there: 2026-12-30). The words may differ, the place does not."""
    low = [l for l in lines if 0.8 < l.center[1] / H < 0.92 and re.search(r"[A-Za-z]{3}", l.text)]
    return low[0] if len(low) == 1 and 0.05 < low[0].center[0] / W < 0.3 else None


def transformed_cards(lines: list[Line], H: int) -> bool:
    """"Cards transformed by Pandora's Box." below the new cards: only the check mark goes on. The dimmed Proceed of the
    Ancient behind it was clicked again and again (2026-12-29)."""
    return any(l.center[1] > 0.9 * H and re.search(r"\btransformed\s*by\b", l.text, re.I) for l in lines)


class Bot:
    counted = (-1, 0)  # (floor, tries) of the enlarged look at the deck count on the map
    rerolled = False  # Driftwood: these cards came from a reroll
    unsynced: dict = {}  # cards on screen more than tracked -> how often the deck view did not settle it
    event_removed: tuple | None = None  # the event option that took a card out of the tracked deck
    live = livelog.OFF  # the records for a program that follows the game (livelog.py)

    def __init__(self, play: bool, max_turns: int | None = None, resume: bool = True, still_secs: float = 5.0,
                 max_runs: int | None = None, draw: bool = True, use_llm: bool = True, stop_at_map: bool = False,
                 mapping: str = "plan", route_line: bool = True, use_ding: bool = True, capture_shop: bool = False,
                 to_shop: bool = False):
        self.play = play
        self.stop_at_map = stop_at_map
        self.use_ding = use_ding  # ding when stuck (user's request, 2026-11-13)
        self.same_sig: tuple | None = None  # what the screen showed, to notice when nothing changes
        self.same_since = time.time()
        self.busy_seen = llm.busy  # the LLM's thinking time that same_since already allows for
        self.dinged = False
        self.unstick_before: tuple[int, list] = (-1, [])  # (floor, what was pressed there and changed the screen)
        self.unstick_tries = 0  # LLM unstick attempts in this stuck spell
        self.solo = solo.Solo()  # whether this is surely a solo run: only such a run may be given up
        self.single = False  # the bot has just clicked "Singleplayer"
        self.unstick_tried: list[str] = []
        self.last_stop = ""
        # Mapping (dashboard, user's choice 2026-11-13): "plan" (whole map, guide rules, the LLM picks),
        # "random" (a random route), "teammates" (follow the room teammates vote for in multiplayer),
        # "off" (the room-by-room choice). route_line: draw the planned route in red.
        self.mapping = mapping if mapping in MAPPING_MODES else "plan"
        self.route_line = route_line
        self.use_route = self.mapping != "off"
        self.route_failures = 0
        self.no_start = 0  # looks at a map with no open room, no current one and no Ancient
        self.room_closed = False  # the planned room was read on the map, but could not be entered
        self.line_to: int | None = None  # the room of the route the red line reaches (None: nothing drawn for it yet)
        self.force_replan = to_shop  # a route saved earlier was not planned for that
        self.use_llm = use_llm and cx.available()
        self.draw = draw
        self.max_runs = max_runs
        self.runs_started = 0
        self.resume = resume
        self.still_secs = still_secs
        self.max_turns = max_turns
        self.ocr = Ocr()
        self.win: GameWindow | None = None
        self.text_cache: dict[tuple[int, str], tuple[str, str]] = {}
        self.text_last: dict[str, tuple] = {}  # card name -> (its key, kind, text) as last hovered
        self.text_proof: dict[tuple, dict[str, bool]] = {}  # statuses -> do worked-out "damage", "block" fit a hovered card?
        self.text_turn: int | None = None  # the turn whose card texts were checked (see recheck_texts)
        self.last_pointer: tuple[int, int] | None = None
        self.turns_played = 0
        self.state = Run.load()
        self.last_note = None
        self.loot_clicks: dict[str, int] = {}
        self.card_skipped = False  # the card reward on this loot screen was skipped
        self.event_seen: tuple | None = None  # the event page whose story was read again
        self.relics: list[str] = []  # relic names from the relic bar (read on the map)
        self.shop_capture = ShopCapture(ROOT / "shots" / "shop") if capture_shop else None
        self.to_shop = to_shop  # take the shortest way to a shop and stop there, buying nothing
        self.shop_floor = -1  # the floor whose shop is finished: leave it
        self.shop_opens = 0  # how often in a row the wares did not open
        self.shop_tries = (-1, 0)  # (floor, how often its wares were opened or gone through)
        self.finished = False  # stopped where the user asked: no unstick attempt
        self.grid_pick: str | None = None  # the card clicked on a "Choose a card to Enchant." grid
        self.grid_tries = (-1, "", 0)  # (floor, prompt, how often), to give up on a grid that stays
        self.relic_slots = -1  # how many relic icons were there when last read
        self.relic_end = 0  # places in the bar up to the last real relic
        self.map_tries = 0
        self.room_unfinished = (-1, 0)  # (floor, how often its map opened before the room was finished)
        self.eruption = giant.Eruption()  # the Waterfall Giant's explosion after 0 HP
        self.foresight = Foresight(cx.monster)  # which moves the enemies are likely to make
        self.intent_places: dict[tuple, tuple[float, float]] = {}  # (enemy x, max HP) -> where its intent was shown
        self.doubts_checked: set[tuple] = set()  # (turn, enemy x) looked at again because the pattern said attack
        self.boss_looks: dict[int, int] = {}  # act -> how often its boss was looked up
        self.smith_card: str | None = None  # the card Qwen4 chose to upgrade at this campfire
        self.shell_seen: tuple | None = None  # (turn, enemy x) whose Hardened Shell showed a number
        self.event_clicks: tuple = (None, [])  # the event page, and the options clicked on it
        self.event_added: tuple | None = None  # the event option whose card was put into the tracked deck
        self.floor_x = 0.443  # where the floor number was last read (this is with 3 potion slots)
        self.watch = TurnWatch()
        self.minus: dict[str, bool] = {}  # is this fight's Strength or Dexterity below 0?
        self.chest_looks = 0  # how often the middle of an open chest was pointed at
        self.synced_floor = -1
        self.last_room = ""  # the kind of room last chosen on the map (a treasure room needs its chest clicked)
        self.pending_play: set[str] = set()
        self.name_cache: dict = {}  # enemy names this fight  # cards the current plan still means to play this turn
        self.prompt_tries = 0
        self.statuses = StatusBook()
        self.told_powers: set = set()  # (enemy, power) that a tooltip named in this fight
        self.intent_cache: dict[tuple, tuple[bool, int, int]] = {}
        self.left: tuple | None = None  # (turn, energy, cards in hand) that the last card played should have left, at least
        self.over_doubted: tuple | None = None  # (turn, cards played) when such a look was repeated
        self.fight_queue: dict | None = None  # the LLM's plan for this turn (see combat_step)
        # Speed: reads reused while nothing they depend on changed (see enrich and step).
        self.slot_cache: dict[tuple, list] = {}  # (turn, enemy x, hp, block) -> status stack numbers
        self.clear_intents: dict[tuple, tuple[int, int]] = {}  # (turn, enemy x) -> (damage, hits) last read for sure
        self.shadow: Shadow | None = None  # the digit matcher reading along (switch "digits")
        self.last_two: tuple | None = None  # the last two pictures of settled_frame, 0.15 s apart
        self.ahead: Ahead | None = None  # reads begun early (off unless the switch "ahead" is on)
        self.intent_seen: dict[tuple, tuple] = {}  # (turn, enemy x) -> (place, attack or not, damage, hits) of its intent
        self.strips: dict = {}  # x, or what else is read there -> (picture of the status icons there, what was read)
        self.intent_read: tuple | None = None  # (key, digits) of the last intents read
        self.intent_retry: int | None = None  # the turn whose missing intents were looked at again
        self.reuse: tuple | None = None  # (time, img, lines, W, H) read right after a card play
        self.split: dict[str, list] = {}  # and how much of it was reading and waiting (see lap)
        self.lap_from = 0.0, 0, 0.0
        self.times: dict[str, float] = {}  # seconds spent on this decision, for the log
        self.blocked: set[tuple[int, str]] = set()
        self.belt: dict[int, object] | None = None  # slot -> Potion, read at the start of a fight; None: not read yet
        self.belt_tries: dict[int, int] = {}  # how often a slot's tooltip was hovered this fight
        self.potion_nudges: set[int] = set()  # the turns the LLM was asked twice about potions this fight
        self.fighting = False  # a fight is on, also while one of its choice screens covers it
        self.last_fight: Combat | None = None  # the fight as last read
        self.blind = 0  # looks in a row at a fight without a living enemy
        self.end_clicks: tuple = (None, 0)  # (turn, how often it was ended)
        self.choice_until = 0.0  # a potion was just used that shows cards to choose from
        self.choice_tries = 0
        self.swaps: set[str] = set()  # potion rewards a held potion was thrown out for, on this loot screen
        self.said: list[str] = []  # its latest messages, for the dashboard
        LOGS.mkdir(exist_ok=True)
        self.log_path = LOGS / time.strftime("%Y%m%d.jsonl")
        if play and ideas.on("livelog"):
            self.live = livelog.LiveLog(lambda: self.log_path, self.state, ocr=self.ocr)

    # ---------- helpers
    def log(self, **rec):
        rec["t"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        with livelog.LOCK, self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def say(self, msg: str):
        print(time.strftime("%H:%M:%S"), msg, flush=True)
        doing.add_line(self.said, msg)

    def pointer(self) -> tuple[int, int]:
        return inputs.cursor_pos()

    def guard(self):
        """Stop if the user moved the mouse since the bot last did."""
        if self.last_pointer is not None:
            x, y = self.pointer()
            if abs(x - self.last_pointer[0]) > 25 or abs(y - self.last_pointer[1]) > 25:
                self.log(kind="stop", reason="pointer moved", left_at=self.last_pointer, now=(x, y))
                raise UserTookOver(f"mouse moved by hand (left at {self.last_pointer}, now at {(x, y)})")
        if not is_foreground(self.win):
            raise UserTookOver("game is not the window in front")

    def try_unstick(self, why: str) -> bool:
        """Ask the vision LLM what to press, press it, and see if the screen moves on. Up to UNSTICK_TRIES per
        stuck spell; every attempt is logged (logs/unstuck.jsonl, screenshot in shots/). True if it worked."""
        if not (self.play and self.use_llm) or self.unstick_tries >= UNSTICK_TRIES:
            return False
        self.unstick_tries += 1
        img = self.frame()
        lines, W, H = self.read(img)
        before = (screen_kind(lines, W, H), tuple(sorted(l.text for l in lines if l.center[1] / H > 0.07)))
        if before[0] == "paused":
            return False  # nothing in the pause menu is worth a guess
        if self.unstick_before[0] != self.state.floor:
            self.unstick_before = self.state.floor, []
        what, desc, reason = unstick.ask(img, lines, why, self.unstick_tried, before[0], self.unstick_before[1])
        self.say(f"unstick {self.unstick_tries}/{UNSTICK_TRIES} ({why}): "
                 + (f"pressing {desc} ({reason}) [{llm.last['seconds']:.1f}s]" if what else f"no answer ({reason})"))
        record = {"why": why, "screen": before[0], "text": " | ".join(before[1])[:600], "choice": desc,
                  "reason": reason, "floor": self.state.floor}
        if what is None:
            unstick.log({**record, "worked": False}, img)
            return False
        try:
            self.guard()
            if what == "esc":
                inputs.key(self.win, "esc")
            else:
                inputs.click(self.win, *what)
            self.live.pressed(desc)
            self.remember_pointer()
            self.move(*REST)
        except (UserTookOver, inputs.NotInFront):
            return False
        pause(1.5)
        img2 = self.frame()
        lines2, W2, H2 = self.read(img2)
        after = (screen_kind(lines2, W2, H2), tuple(sorted(l.text for l in lines2 if l.center[1] / H2 > 0.07)))
        worked = after != before
        if after[0] == "paused" and what == "esc":  # it closed nothing and opened the pause menu: back to the game
            self.click_line(lines2, W2, H2, ["resume"])
            worked = False
        # A card that gets marked as chosen changes the picture, not the text: worth telling the model.
        marked = not worked and img2.shape == img.shape and float(
            (cv2.absdiff(img2, img)[int(0.07 * H):].max(axis=2) > 40).mean()) > 0.002
        self.unstick_tried.append(desc + (" (the text stayed, but the picture changed: it may be chosen now)" if marked else ""))
        unstick.log({**record, "worked": worked, "after": after[0]}, img)
        self.say("  the screen changed: carrying on" if worked else "  nothing changed")
        if worked:
            self.unstick_before[1].append(desc)
            self.same_since = self.idle_since = time.time()
            self.dinged, self.map_tries = False, 0
            self.unstick_tries, self.unstick_tried = 0, []
        return worked

    def log_unstuck_result(self, outcome: str) -> None:
        if self.unstick_tried:
            unstick.log({"why": outcome, "tried": self.unstick_tried, "worked": False})

    def stuck_ding(self, why: str) -> None:
        self.live.stuck(why)
        if self.use_ding and self.play and not self.dinged:
            self.dinged = True
            ding()
            self.say(f"  ding: stuck ({why})")
            self.log(kind="stuck", why=why)

    def watch_progress(self, lines, H, kind: str) -> None:
        """Ding once if the screen has shown the same thing for STUCK_SECS while playing (the top bar's
        clock is left out). Any change ends the episode."""
        sig = (kind, tuple(sorted(l.text for l in lines if l.center[1] / H > 0.07)))
        now = time.time()
        thought, self.busy_seen = llm.busy - getattr(self, "busy_seen", llm.busy), llm.busy
        if getattr(self, "shop_capture", None) is not None and self.shop_capture.running:
            self.same_sig, self.same_since = sig, now  # waiting in the shop on purpose: not stuck
            return
        if kind == "paused":
            self.same_sig, self.same_since = sig, now  # the user paused the game
            return
        # Small text is read a little differently each time, which looked like a change on a screen where every
        # step found nothing to do (7.5 minutes, run 7). There the time since the last step that worked counts.
        self.idle_since = getattr(self, "idle_since", now) + thought
        if kind in REWARD_KINDS and now - self.idle_since > STUCK_SECS:
            why = f"nothing worked on the {kind} screen for {now - self.idle_since:.0f} s"
            self.stuck_ding(why)
            if not self.try_unstick(why) and self.unstick_tries >= UNSTICK_TRIES:
                self.idle_since = now  # another full wait before the next round of tries
                self.unstick_tries, self.unstick_tried = 0, []
            self.busy_seen = llm.busy
            self.same_sig, self.same_since = sig, now
            return
        if sig != self.same_sig and not (kind == "unknown" and self.same_sig and unstick.alike(self.same_sig, sig)):
            self.same_sig, self.same_since, self.dinged = sig, now, False
            return
        self.same_since += thought  # nothing changes while the LLM thinks: that is not stuck
        limit = STUCK_SECS
        if kind == "unknown":  # in a fight it may just be a long animation: more patience there
            limit = UNKNOWN_SECS * (3 if getattr(self, "name_cache", None) else 1)
        if now - self.same_since > limit:
            why = f"the {kind} screen has not changed for {now - self.same_since:.0f} s"
            self.stuck_ding(why)
            if not self.try_unstick(why) and self.unstick_tries >= UNSTICK_TRIES:
                self.same_since = now + STUCK_SECS - limit  # another full wait before the next round of tries
                self.unstick_tries, self.unstick_tried = 0, []
            self.busy_seen = llm.busy  # its answers are part of getting unstuck, not of a decision

    def wait_until_free(self, why: str):
        """Paused because the user took the mouse: carry on once the game is in front and the mouse has
        been still for a few seconds."""
        self.say(f"paused: {why}. Resumes when the game is in front and the mouse is still for "
                 f"{self.still_secs:.0f} s (Ctrl+C to quit)")
        self.log(kind="pause", reason=why)
        self.live.interrupted(why)
        set_state("paused", why)
        last, still_since = self.pointer(), time.time()
        while True:
            pause(0.25)
            now = self.pointer()
            if abs(now[0] - last[0]) > 3 or abs(now[1] - last[1]) > 3 or not is_foreground(self.win):
                last, still_since = now, time.time()
                continue
            if time.time() - still_since >= self.still_secs:
                break
        self.remember_pointer()
        self.solo.doubt(time.time())  # or have opened another run
        self.single = False
        self.forget_texts()  # the user may have played cards meanwhile
        self.watch.turn = self.watch.ended = None  # or turns
        self.intent_cache.clear()
        self.clear_intents.clear()
        self.intent_seen.clear()
        self.say("resumed")
        self.log(kind="resume")
        set_state("playing")
        self.same_since, self.dinged = time.time(), False

    def lap(self, what: str, seconds: float) -> None:
        """A part of a decision is done: note its time, and in `split` [seconds of reading, reads, seconds of waiting in
        pause()] within it. The rest is the LLM, screenshots and the bot's own arithmetic."""
        self.times[what] = seconds
        now = self.ocr.spent, self.ocr.reads, waits.waited
        self.split[what] = [round(b - a, 2) for a, b in zip(self.lap_from, now)]
        self.lap_from = now

    def remember_pointer(self):
        self.last_pointer = self.pointer()

    def move(self, fx, fy):
        self.guard()
        x, y = self.pointer()
        tx, ty = self.win.to_screen(fx * self.win.width, fy * self.win.height)
        if abs(x - tx) > 1 or abs(y - ty) > 1:  # else it is there already
            inputs.move(self.win, fx, fy)
        self.remember_pointer()

    def frame(self) -> np.ndarray:
        return grab(self.win)

    def settled_frame(self, timeout: float = 4.0) -> np.ndarray:
        """Wait until the picture stops changing (cards dealt, animations done)."""
        prev_full = self.frame()
        prev = cv2.resize(prev_full, (320, 180))
        t0 = time.time()
        while True:
            pause(0.15)
            cur_full = self.frame()
            self.last_two = prev_full, cur_full
            cur = cv2.resize(cur_full, (320, 180))
            full = float(np.mean(cv2.absdiff(prev, cur)))
            # The bottom band (hand, energy, End Turn) decides: enemies' idle animations kept the whole
            # picture moving and the first read of each turn waited about 3 s. A big change anywhere still
            # means a transition is under way.
            band = float(np.mean(cv2.absdiff(prev[130:], cur[130:])))
            if (band < 1.2 and full < 4.0) or time.time() - t0 > timeout:
                return cur_full
            prev, prev_full = cur, cur_full

    def hover_wait(self, region, timeout: float = 0.6, min_wait: float = 0.12):
        """After a hover: wait until the region (x0, x1, y0, y1 fractions) has changed (card raised, tooltip
        shown) and is still again, instead of a fixed pause. Returns the last frame."""
        def crop(img):
            H, W = img.shape[:2]
            c = img[int(region[2] * H):int(region[3] * H), int(region[0] * W):int(region[1] * W)]
            return cv2.resize(c, (160, 120)) if c.size else c
        t0 = time.time()
        pause(min_wait)
        img = self.frame()
        first = prev = crop(img)
        changed = False
        while time.time() - t0 < timeout:
            pause(0.05)
            img = self.frame()
            cur = crop(img)
            if cur.size == 0:
                break
            if not changed and float(np.mean(cv2.absdiff(first, cur))) > 4:
                changed = True
            elif changed and float(np.mean(cv2.absdiff(prev, cur))) < 1.0:
                return img
            prev = cur
        return img

    def read(self, img):
        H, W = img.shape[:2]
        lines = self.ocr.read(img)
        return lines, W, H

    # ---------- card text
    def text_key(self, c: Combat, card: Card) -> tuple:
        # The text only changes with the player's statuses (Strength, Weak), Tender and what doubles block (a relic,
        # Unmovable), so it is kept across turns.
        more = (("Tender", self.watch.cards) if self.watch.tender else (),
                (c.double_in == 0) + (self.watch.unmovable and not self.watch.guarded))
        return card.name, tuple(sorted((k, v) for k, v in c.statuses.items() if k in TEXT_STATUSES)), more

    def relics_left(self) -> list[str]:
        """The relics without those that work once and are used up: their icon stays on the bar."""
        return [r for r in self.relics if r not in self.state.used_up]

    def forget_texts(self) -> None:
        self.text_cache.clear()
        self.text_last.clear()
        self.text_proof.clear()

    def derived_text(self, card: Card, key: tuple) -> tuple[str, str, set[str]] | None:
        """The card's (kind, text, kinds of numbers) worked out from its last read, when only Strength, Dexterity, Weak or
        Frail changed since (cardtext.py). None: hover it."""
        last = self.text_last.get(card.name)
        known = cx.card(card.name) if last and cx.available() else None
        if not known or cx.proper_name(card.name) != card.name or self.watch.tender:
            return None
        if (last[0][2] != key[2] or key[2][1]) and re.search(r"\d\s*Block", last[2], re.I):
            return None  # doubled block (Pael's Legion, Unmovable): only hovering tells
        before, now = dict(last[0][1]), dict(key[1])
        if {*before, *now} - {"Strength", "Dexterity", "Weak", "Frail"}:
            return None
        got = derive(last[1], last[2], before, now, known.get("text_upgraded" if card.name.endswith("+") else "text") or "")
        return (last[1], *got) if got else None

    def recheck_texts(self, c: Combat) -> None:
        """Once a turn, read one attack again: a status drawn without a number (Shrink: 30% less damage) is not
        noticed otherwise, and the card texts kept from the turn before would promise too much damage."""
        if not self.play or c.turn == self.text_turn:
            return
        self.text_turn = c.turn
        for card in c.hand:
            key = self.text_key(c, card)
            old = self.text_cache.get(key)
            before = re.findall(r"(\d+)\s*damage", old[1], re.I) if old else []
            if not before:
                continue
            del self.text_cache[key]
            self.text_last.pop(card.name, None)  # really hover it
            new = self.card_text(c, card)
            now = re.findall(r"(\d+)\s*damage", new[1], re.I)
            if not now:  # not read this time
                self.text_cache[key] = old
            elif now != before:
                self.say(f"  {card.name} now does {now[0]} damage instead of {before[0]}: reading the cards again")
                self.forget_texts()
                self.text_cache[key] = new
            return

    def name_upgrades(self, c: Combat, img) -> None:
        """The next card in hand can hide the "+" of a name. The game writes the names of upgraded cards in green, which still
        shows it (measured on 38 names, see livelog.upgraded). Without it such a card was played, looked up and played on as a normal one."""
        for card in c.hand:
            if card.name != "Unknown card" and not re.search(r"\+\d*$", card.name) and livelog.upgraded(img, card.x, card.y):
                card.name += "+"

    def card_text(self, c: Combat, card: Card) -> tuple[str, str]:
        """Hover the card and read its kind and text from the raised card."""
        key = self.text_key(c, card)
        if key in self.text_cache:
            return self.text_cache[key]
        if not self.play:
            # Advise mode never moves the mouse; known starter text is used instead.
            return "", ""
        worked_out = self.derived_text(card, key)
        proof = self.text_proof.setdefault(key[1:], {})
        if worked_out and all(proof.get(what) for what in worked_out[2]):  # one of each kind was hovered and fitted
            self.text_cache[key] = worked_out[:2]
            return worked_out[:2]
        self.move(card.x, 0.9)
        img = self.hover_wait((max(0, card.x - 0.11), min(1, card.x + 0.11), 0.6, 0.975), timeout=0.7)
        H, W = img.shape[:2]
        x0, x1 = int(max(0, card.x - 0.11) * W), int(min(1, card.x + 0.11) * W)
        y0, y1 = int(0.79 * H), int(0.975 * H)
        lines = self.ocr.read(img[y0:y1, x0:x1])
        kind, body_y, parts = "", None, []
        for l in lines:
            w = l.text.strip().lower()
            if w in KIND_WORDS and not kind:
                kind, body_y = KIND_WORDS[w], l.box[1] + l.box[3]
        for l in lines:
            if body_y is not None and l.box[1] >= body_y - 2 and l.text.strip().lower() not in KIND_WORDS:
                parts.append(l)
        # Reading order: rows top to bottom, words left to right (in OCR order the words of a row came out
        # scrambled: "end your the of At turn, ... take 3 inyour damage").
        out = (kind, join_text(parts, img.shape[0]))
        if own := other_cards_text(card.name, *out):
            self.say(f"  {card.name}: another card's text was read ({out[1][:60]!r}); taking its own")
            self.log(kind="wrong_text", card=card.name, read=out[1][:200])
            return own  # not kept: it is read again at the next look
        self.text_cache[key] = out
        if out[1]:
            self.text_last[card.name] = key, *out
            if worked_out:
                fits = re.findall(r"\d+", out[1]) == re.findall(r"\d+", worked_out[1])
                for what in worked_out[2]:
                    proof[what] = fits and proof.get(what, True)
        return out

    # ---------- combat details: small numbers, intents, statuses
    def crop_read(self, img, x0, x1, y0, y1, scale):
        """OCR a region (fractions) and return (text, fx, fy) in window fractions, health bars left out."""
        H, W = img.shape[:2]
        out = []
        place = int(x0 * W), int(x1 * W), int(y0 * H), int(y1 * H)
        lines = self.ahead.take(img, place, scale) if self.ahead else None
        if lines is None:
            lines = self.ocr.read(img[place[2]:place[3], place[0]:place[1]], scale=scale)
        for l in lines:
            if FRAC.match(l.text.strip()):
                continue
            out.append((l.text.strip(), x0 + l.center[0] / W, y0 + l.center[1] / H))
        return out

    def read_strip(self, img, x: float, others=()) -> list:
        """The numbers under the health bar at x. A strip that looks the same as at the last look is not read again: a
        number that changed differs strongly in some pixels, a glow or a moving background only a little."""
        read = self.same_strip(img, round(x, 2), strip_region(x))
        left = far_left(x, others)
        if left is not None:
            read = [r for r in self.same_strip(img, (round(x, 2), "left"), left)
                    if x - 0.165 < r[1] < x - 0.08 and all(abs(r[1] - o[1]) > 0.012 for o in read)] + read
        return read

    def same_strip(self, img, key, region) -> list:
        x0, x1, y0, y1 = region
        H, W = img.shape[:2]
        now = img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
        before = self.strips.get(key)
        if before and before[0].shape == now.shape and before[1] == region and int(cv2.absdiff(before[0], now).max()) < SAME_STRIP:
            return before[2]
        read = self.crop_read(img, *region, 3.0)
        self.strips[key] = (now.copy(), region, read)
        return read

    def whole_row(self, img, c: Combat) -> None:
        """Read the player's icons once more, on a wider crop, if some must be missing: there were more of them earlier in
        the fight, or the row goes on to the edge of what is read otherwise (the Queen, run 20: 3 of about 8 read)."""
        slots = c.status_slots
        if len(slots) < self.watch.icons or any(fx > c.player_x + 0.045 for fx, _, _ in slots):
            region = long_row(c.player_x, c.player_y, c.enemies)
            H, W = img.shape[:2]
            now = img[int(region[2] * H):int(region[3] * H), int(region[0] * W):int(region[1] * W)]
            before = self.strips.get("row")
            if before and before[0].shape == now.shape and before[1] == region and int(cv2.absdiff(before[0], now).max()) < SAME_STRIP:
                read = before[2]
            else:
                read = self.crop_read(img, *region, 3.0)
                self.strips["row"] = (now.copy(), region, read)
            line = float(np.median([y for _, y, _ in slots])) if slots else c.player_y + 0.037
            for t, fx, fy in read:
                if DIGITS.match(t) and int(t) < 100 and abs(fy - line) < 0.012 and all(abs(fx - x) > 0.012 or abs(fy - y) > 0.02 for x, y, _ in slots):
                    slots.append((fx, fy, int(t)))
        self.watch.icons = max(self.watch.icons, len(slots))

    def tooltip(self, fx, fy, region, min_wait: float = 0.15) -> str:
        """Hover a point and read the text in region (x0, x1, y0, y1 fractions)."""
        self.move(fx, fy)
        img = self.hover_wait((max(0, region[0]), min(1, region[1]), max(0, region[2]), min(1, region[3])),
                              timeout=min_wait + 0.65, min_wait=min_wait)
        H, W = img.shape[:2]
        x0, x1, y0, y1 = (max(0, region[0]), min(1, region[1]), max(0, region[2]), min(1, region[3]))
        lines = self.ocr.read(img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)])
        return join_text(lines, H)

    def enrich(self, img, c: Combat):
        """Small numbers the full-screen read misses, intents as attack or not, and status names."""
        # Enemy numbers are read again only when an enemy's HP or block changed, or after a card that could
        # debuff them (that clears these caches): a block or power card changes nothing there.
        if c.enemies:
            key = (c.turn, tuple((round(e.x, 2), e.hp, e.block) for e in c.enemies))
            if self.intent_read is None or self.intent_read[0] != key:
                sure = self.intent_read is not None  # no card that changes intents was played since
                self.intent_read = (key, self.crop_read(img, *intents_region(c.enemies), 2.0))
                if sure and self.play:
                    self.drop_popups(img, c, self.intent_read[1])
            assign_intents(c.enemies, self.intent_read[1])
        owners = [(c.player_x, c)] + [(e.x, e) for e in c.enemies]
        for x, who in owners:
            if who.status_slots:
                continue
            key = None if who is c else (c.turn, round(x, 2), who.hp, who.block)
            if key is not None and key in self.slot_cache:
                who.status_slots.extend(self.slot_cache[key])
                continue
            for t, fx, fy in self.read_strip(img, x, () if who is c else [o for o, w in owners if w is not who and (w is c or w.hp > 0)]):
                if who is c and fy - c.player_y < 0.02:
                    continue  # the block number, read a second time beside the bar
                if DIGITS.match(t) and int(t) < 100:  # stacks are small; a big number is a misread
                    who.status_slots.append((fx, fy, int(t)))
            if key is not None:
                self.slot_cache[key] = list(who.status_slots)
        self.whole_row(img, c)
        settle_slots(c.enemies)
        hovered = self.intent_details(img, c)
        for x, who in owners:
            powers = self.monster_powers(who) if who is not c else []
            titles = [*powers, *cx.power_names()]  # Plow's text names Strength, and its icon was saved as Strength
            steam = who is not c and self.name_cache.get((round(x, 2), who.max_hp)) == giant.NAME
            for fx, fy, n in who.status_slots:
                if steam and n >= giant.MIN_STEAM and giant.POWER not in who.statuses:
                    who.statuses[giant.POWER] = n  # the only number of this boss that gets so high
                    continue
                name = looks = self.statuses.identify(img, fx, fy)
                never = frozenset()
                if looks is not None and who is not c and looks in (alien := self.not_its_own(who)):
                    never = alien & NOT_FOES
                    # The Skulking Colony's Hardened Shell passed for Minion, Intangible for Demon Form, and hits were wasted on
                    # both (run 23). Go by the other pictures, else hover it as a new icon.
                    name = self.statuses.identify(img, fx, fy, but=alien)
                if name is None and self.play and not self.statuses.is_unknown(img, fx, fy):
                    ix, iy = icon_center(fx, fy)
                    where = (ix - 0.3, ix + 0.3, iy - 0.35, iy + 0.12)
                    text = self.tooltip(ix, iy, where)
                    hovered = True
                    name = name_from_tooltip(text, titles)
                    if name is None and who is not c and c.turn > 1:
                        # Run 5: no tooltip on the picture of a big boss, most likely because it moves and looked "changed".
                        self.move(*REST)
                        pause(0.2)
                        text = self.tooltip(ix, iy, where, 0.8)
                        name = name_from_tooltip(text, titles)
                    left = [p for p in powers if p not in who.statuses]
                    if name is None and not text.strip() and c.turn == 1 and len(left) == 1:
                        # No tooltip read: the monster data says which power it starts with (Vantom: Slippery 9).
                        # Not learned: later in a fight this once saved Strength's sword as Reattach.
                        name = left[0]
                        self.say(f"  status icon taken from the monster data: {name}")
                    elif name:
                        self.told_powers.add((round(x, 2), name))
                        self.statuses.learn(name, img, fx, fy)
                        self.say(f"  learned status icon: {name}")
                    else:
                        self.statuses.mark_unknown(img, fx, fy)
                        self.say(f"  status icon not recognized (tooltip: {text[:80]!r}); not hovered again this fight")
                if name is None:  # its tooltip was not read, but the monster data has one power with this amount
                    same = [p for p, k in self.power_amounts(who) if k == n and p not in who.statuses] if who is not c else []
                    if not same and who is not c:  # or its last move gave it one (Soul Fysh's Fade: Intangible 2, 1 left)
                        same = [p for p, k in self.foresight.gained(c.turn, self.name_cache.get((round(x, 2), who.max_hp), ""),
                                                                    who.max_hp, x) if n in (k, k - 1) and p not in who.statuses]
                    name = same[0] if len(same) == 1 else None
                    if name is None and looks is not None:  # it looks like a power it cannot have: the one of its own not seen yet
                        left = [p for p in powers if p not in who.statuses]
                        name = left[0] if len(left) == 1 else looks if looks not in never else None
                if name in STATUS_CAP and n > STATUS_CAP[name] and not (who is c and self.watch.for_good(name, n, [
                        cx.monster(m) if (m := self.name_cache.get((round(e.x, 2), e.max_hp))) and cx.available() else None
                        for e in c.enemies])):
                    self.say(f"  {name} {n} looks misread; counting it as 1")
                    n = 1
                who.statuses[name or "?"] = who.statuses.get(name or "?", 0) + n
        for e in c.enemies:
            # The number of a Hardened Shell is gone once this turn's HP loss is used up: nothing more gets through.
            who = (c.turn, round(e.x, 2))
            if "Hardened Shell" in e.statuses:
                self.shell_seen = who
            elif e.hp > 0 and self.shell_seen == who:
                e.statuses["Hardened Shell"] = 0
        if hovered:
            self.move(*REST)
            pause(0.2)

    def expect(self, c: Combat) -> Foresight | None:
        """What the enemies' orders of moves say about this turn, before a card was played in it: after that, the numbers of
        the bot's own hits float about."""
        if not (self.play and ideas.on("patterns") and cx.available()) or self.watch.cards:
            return None
        seen = []
        for e in c.enemies:
            m = cx.monster(self.name_cache.get((round(e.x, 2), e.max_hp), ""))
            known = m["name"] if m and m["name"] != giant.NAME else ""  # the Giant's explosion is not in its order
            seen.append(Seen(known, e.max_hp, e.hp, e.intent_damage if e.intent_pos else 0, e.intent_hits, 0, False, e.x))
        return self.foresight.peek(c.turn, seen, c.hp, c.block)

    def intent_details(self, img, c: Combat) -> bool:
        """Each intent number's tooltip: attack or not, damage and hits. True if the mouse hovered."""
        hovered = False
        expected = self.expect(c)
        for i, e in enumerate(c.enemies):
            if e.intent_pos is None:
                continue
            nx, ny = e.intent_pos
            who = (c.turn, round(e.x, 2))
            key = (*who, e.intent_damage)  # an intent stays the same while its number does
            if key in self.intent_cache:
                e.intent_attack, dmg, hits = self.intent_cache[key]
            elif self.play:
                red = red_icon(img, nx, ny)
                number = e.intent_damage, e.intent_hits
                trusted = red and expected is not None and expected.shows(i, *number)
                if trusted and ideas.on("intents"):
                    e.intent_attack = True
                    self.intent_cache[key] = (True, *number)
                    self.clear_intents[who] = number
                    self.intent_seen[who] = ((nx, ny), True, *number)
                    self.log(kind="intents", what="attack", turn=c.turn, number=number, used=True)
                    continue
                t0 = time.time()
                # At the left edge (Crusher) the tooltip stands right of the enemy.
                text = self.tooltip(nx + 0.016, ny - 0.02, (nx - 0.3, nx + 0.08, ny - 0.1, ny + 0.14) if nx > 0.35
                                    else (nx, nx + 0.37, ny - 0.1, ny + 0.26))
                hovered = True
                attack, dmg, hits = parse_intent_tooltip(text)
                if trusted:  # was the tooltip needed? For tools.intentreport.py
                    self.log(kind="intents", what="attack", turn=c.turn, number=number, used=False, tooltip=(attack, dmg, hits),
                             text=text[:80], seconds=round(time.time() - t0, 2))
                if attack is False and not red and e.intent_damage >= WITH_SHIELD and not IDLE.search(text) and self.stays(e):
                    # A shield has no number: one that stays belongs to the sword beside it. Aeonglass attacked for 29 and
                    # blocked, the shield's tooltip was read, and the bot took the 29 with hardly any block (run 16). The
                    # same with the Waterfall Giant's 30 beside its buff (2026-12-29).
                    attack, dmg, hits = True, 0, 1
                    self.say(f"  intent {e.incoming}: the tooltip is of what it does beside it; the number is an attack")
                    self.log(kind="intent_shield", number=e.intent_damage, tooltip=text)
                if attack is None or (red and not attack):  # once more, nearer the number, on both sides of it
                    first = text
                    text = self.tooltip(nx + 0.007, ny - 0.015, around_intent(nx, ny))
                    attack, dmg, hits = parse_intent_tooltip(text)
                    number = e.intent_damage
                    if red and not attack:
                        attack, dmg, hits = True, 0, 1  # the number on the screen counts: never walk into a hit
                    elif attack is None:
                        self.look_past_popup(c, e)  # the damage number of the bot's own hit, still floating there
                    self.say(f"  intent {number}: {'red' if red else 'not red'}, tooltip {first[:60]!r}, then {text[:60]!r}: "
                             + ("an attack" if attack else "not an attack" if attack is False else
                                f"no intent; counting {e.incoming}"))
                    self.log(kind="intent_unclear", number=number, red=red, first=first, second=text, attack=attack,
                             counted=e.incoming)
                    if attack is None:
                        continue
                if attack is False:
                    self.log(kind="intent_other", turn=c.turn, number=e.intent_damage, red=red, tooltip=text)
                e.intent_text = text
                e.intent_attack = attack
                self.intent_cache[key] = (attack, dmg, hits)
            else:
                e.intent_attack, dmg, hits = red_icon(img, nx, ny), 0, 1
            if e.intent_attack and lost_digit(dmg, e.intent_damage):  # "17 damage" cut off to "7 damage"
                self.log(kind="lost_digit", where="tooltip", turn=c.turn, read=dmg, counted=e.intent_damage, text=e.intent_text[:120])
                self.intent_cache[key] = (True, e.intent_damage, hits)
                e.intent_hits = hits
            elif e.intent_attack and dmg:
                e.intent_damage, e.intent_hits = dmg, hits
            if e.intent_attack:
                self.clear_intents[who] = (e.intent_damage, e.intent_hits)
            if e.intent_attack is not None:
                self.intent_seen[who] = ((nx, ny), e.intent_attack, e.intent_damage, e.intent_hits)
        return hovered

    def drop_popups(self, img, c: Combat, digits: list) -> None:
        """Take numbers that are no intents out of `digits` without hovering: the damage of the bot's own hits floats above
        an enemy for a moment, and each one cost two hovers and a wait (5 s instead of 2). An enemy's intent stays in its
        place while the turn lasts, so a number elsewhere, with no red icon beside it, is none. If the intent itself is
        hidden, what was read for sure earlier this turn counts. While no attack is known, only small numbers go. Not
        for enemies that a hit can stun: their intent changes."""
        for e in c.enemies:
            seen = self.intent_seen.get((c.turn, round(e.x, 2)))
            if seen is None or e.hp <= 0 or any(k[1] == e.max_hp and abs(k[0] - e.x) < 0.04
                                                for k in (*self.watch.above, *self.watch.stunned)):
                continue
            place, attack, dmg, hits = seen
            near = [d for d in digits if INTENT.match(d[0]) and abs(d[1] - e.x) < 0.07 and 0.12 < d[2] < e.y - 0.08]
            there = [d for d in near if abs(d[1] - place[0]) < 0.02 and abs(d[2] - place[1]) < 0.03]
            away = [d for d in near if d not in there]
            if not away or any(red_icon(img, d[1], d[2]) for d in away):
                continue
            if not attack and any(int(INTENT.match(d[0])[1]) >= WITH_SHIELD for d in away):
                continue  # it may be the sword beside a shield, seen only now: intent_details checks whether it stays
            for d in away:
                digits.remove(d)
            if not there and attack:
                e.intent_pos, e.intent_attack, e.intent_damage, e.intent_hits = place, True, dmg, hits
                self.intent_cache[(c.turn, round(e.x, 2), dmg)] = (attack, dmg, hits)

    def stays(self, e) -> bool:
        """Is the number above an enemy still there a moment later? The damage of the bot's own hits floats away."""
        self.move(*REST)
        pause(0.6)
        nx, ny = e.intent_pos
        again = self.crop_read(self.frame(), max(0, nx - 0.08), min(1, nx + 0.08), max(0, ny - 0.06), ny + 0.06, 2.0)
        return any((m := INTENT.match(t.strip())) and int(m[1]) == e.intent_damage and abs(fx - nx) < 0.015 and abs(fy - ny) < 0.015
                   for t, fx, fy in again)

    def look_past_popup(self, c: Combat, e) -> None:
        """A number above an enemy that is no intent (not red, no tooltip): look for the real one once it is gone.
        If none shows, the attack read for sure earlier this turn still counts."""
        self.move(*REST)
        pause(0.6)
        img = self.frame()
        digits = self.crop_read(img, max(0, min(0.45, e.x - 0.12)), 1.0, 0.12, 0.665, 2.0)
        if self.intent_read is not None:
            self.intent_read = (self.intent_read[0], digits)
        e.intent_pos, e.intent_damage, e.intent_hits, e.intent_attack = None, 0, 1, None
        assign_intents([e], digits)
        if e.intent_pos is not None and (red_icon(img, *e.intent_pos) or e.intent_damage >= WITH_SHIELD and self.stays(e)):
            # a number that stays is an attack, even if its icon does not look red (Waterfall Giant, 2026-12-29)
            e.intent_attack = True
            self.clear_intents[(c.turn, round(e.x, 2))] = (e.intent_damage, e.intent_hits)
            return
        e.intent_pos, e.intent_damage, e.intent_hits = None, 0, 1
        sure = self.clear_intents.get((c.turn, round(e.x, 2)))
        if sure:
            e.intent_damage, e.intent_hits = sure
            e.intent_attack = True

    def reread_intents(self, c: Combat):
        """At the start of a turn the intent numbers appear a moment after the screen settles, so an enemy
        with no number is looked at once more (once per turn) before deciding."""
        if not self.play or self.intent_retry == c.turn:
            return
        if not any(e.hp > 0 and e.intent_pos is None for e in c.enemies):
            return
        self.intent_retry = c.turn
        expected = self.expect(c)
        quiet = expected is not None and all(expected.quiet(i) for i, e in enumerate(c.enemies) if e.hp > 0 and e.intent_pos is None)
        if quiet and ideas.on("intents"):
            self.log(kind="intents", what="quiet", turn=c.turn, used=True)
            return
        without, t0 = [e for e in c.enemies if e.hp > 0 and e.intent_pos is None], time.time()
        pause(0.5)
        img = self.frame()
        self.intent_read = None
        assign_intents(c.enemies, self.crop_read(img, *intents_region(c.enemies), 2.0))
        if self.intent_details(img, c):
            self.move(*REST)
            pause(0.2)
        if quiet:
            self.log(kind="intents", what="quiet", turn=c.turn, used=False, seconds=round(time.time() - t0, 2),
                     found=[e.incoming for e in without if e.incoming])

    def deck_select_step(self, img, lines, W, H, prompt: str) -> bool:
        """'Choose a card to Enchant.' and the like: a grid of the deck. Once a card is chosen the game shows it
        before and after (two big copies with arrows) and waits for the check mark. Nothing is added to the
        tracked deck (this screen once looked like a card reward and added Bash on every click)."""
        shown = preview_names(lines, W, H)
        if shown:
            right = self.grid_pick is None or same_card(shown[0], self.grid_pick)
            self.say(f"deck select: {prompt} -> " + (f"confirming {shown[0]}" if right else
                                                      f"the game shows {shown[0]}, not {self.grid_pick}; going back"))
            if self.play:
                self.count_grid_try(prompt)
                self.guard()
                inputs.click(self.win, *(CONFIRM if right else shopread.BACK))
                if right:
                    self.grid_pick = None
                    self.track_copy(prompt, clean_name(shown[0]))
                    self.track_transform(prompt, clean_name(shown[0]))
                self.remember_pointer()
                self.move(*shopread.PARK)
                pause(1.2)
            return True
        if self.play:  # a card under the mouse shows a tooltip that covers its neighbours' names
            self.move(*shopread.PARK)
            pause(0.4)
            lines, W, H = self.read(self.frame())
        grid = [g for g in read_grid(lines, W, H) if clean_name(g.name) != "Unknown card"]
        if not grid:
            return False
        names = [clean_name(g.name) for g in grid]
        effect = " ".join(l.text for l in lines if l.center[0] / W > 0.74 and 0.85 < l.center[1] / H < 0.99)
        pick, reason, source = 0, "first card", "rules"
        if self.use_llm:
            st = self.state
            pick, reason, source = decide_deck_select(prompt, effect, names, st.deck, st.build, 0,
                                                      st.notes.run_lines())
        self.say(f"deck select: {prompt} ({effect}) -> {source}: {names[pick]} ({reason})")
        self.log(kind="deck_select", prompt=prompt, effect=effect, pick=names[pick], source=source, reason=reason)
        if not self.play:
            return False
        self.count_grid_try(prompt)
        copy = COPY.search(prompt)
        if not (copy and self.grid_pick):  # chosen already: a second click would take it back
            self.grid_pick = names[pick]
            self.guard()
            inputs.click(self.win, grid[pick].x, grid[pick].y)
            self.remember_pointer()
            self.move(*shopread.PARK)
            pause(1.0)
        if copy:  # Dolly's Mirror: the card is only marked, no big picture of it comes; the check mark takes it
            lines, W, H = self.read(self.frame())
            if not preview_names(lines, W, H) and any(COPY.search(l.text) for l in lines):
                self.guard()
                inputs.click(self.win, *CONFIRM)
                self.remember_pointer()
                self.move(*shopread.PARK)
                pause(1.2)
                lines, W, H = self.read(self.frame())
                if not any(COPY.search(l.text) for l in lines):
                    self.track_copy(prompt, self.grid_pick)
                    self.grid_pick = None
        return True

    def track_copy(self, prompt: str, name: str) -> None:
        if COPY.search(prompt):
            same = next((d for d in self.state.deck.cards if same_card(d.name, name)), None)
            self.state.add(name, *((same.kind, same.text, same.cost) if same else ("", "", None)))
            self.say(f"  deck: added a copy of {name}")

    def track_transform(self, prompt: str, name: str) -> None:
        """The card is gone; the count on screen then makes sync_deck read what it became."""
        card = next((d for d in self.state.deck.cards if same_card(d.name, name)), None)
        if re.search(r"transform", prompt, re.I) and card is not None:
            self.state.deck.cards.remove(card)
            self.state.save()
            self.say(f"  deck: {card.name} was transformed")

    def many_select_step(self, lines, W, H, prompt: str, n: int, action: str) -> bool:
        """'Choose 2 cards to Remove.' (an event): click that many different cards, then the check mark until the
        screen is gone. The clicks are never repeated, because a second click would take a card back."""
        self.move(*shopread.PARK)
        pause(0.4)
        lines, W, H = self.read(self.frame())
        grid = [g for g in read_grid(lines, W, H) if clean_name(g.name) != "Unknown card" and g.y < 0.85]
        if len(grid) < n:
            self.count_grid_try(prompt)
            self.say(f"card choice: {prompt} -> only {len(grid)} cards read; looking again")
            return False
        st, picks = self.state, []
        while len(picks) < n:
            left = [g for g in grid if g not in picks]
            names = [clean_name(g.name) for g in left]
            if action in ("remove", "transform"):
                i, _ = best_removal(left, st.deck, st.floor)
            elif action == "upgrade":
                i, _ = best_upgrade(left, st.deck, st.floor)
            else:
                from .builds import tier_value
                i = max(range(len(names)), key=lambda k: tier_value(names[k]) or 0.0)  # the highest-rated card
                if self.use_llm:
                    i = decide_deck_select(prompt, "", names, st.deck, st.build, i, st.notes.run_lines())[0]
            picks.append(left[i or 0])
        chosen = [clean_name(g.name) for g in picks]
        self.say(f"card choice: {prompt} -> {', '.join(chosen)}")
        self.log(kind="many_select", prompt=prompt, picks=chosen)
        for g in picks:
            self.guard()
            inputs.click(self.win, g.x, g.y)
            self.remember_pointer()
            self.move(*shopread.PARK)
            pause(1.0)
        for _ in range(4):
            img = self.frame()
            self.save_shot(img, "many_select")  # to check the layout
            lines, W, H = self.read(img)
            if not many_prompt(lines, H) and not any(l.text.strip().lower() in KIND_WORDS for l in lines):
                break
            self.guard()
            inputs.click(self.win, *CONFIRM)
            self.remember_pointer()
            self.move(*shopread.PARK)
            pause(1.5)
        else:
            raise Stuck(f"the '{prompt}' screen did not go away after {n} cards and the check mark")
        if action == "add":  # Room Full of Cheese: "Choose 2 Common Cards to Add to Your Deck."
            for g in picks:
                st.add(clean_name(g.name), g.kind, g.text, None)
        for name in chosen if action != "add" else []:
            card = next((c for c in st.deck.cards if same_card(c.name, name)), None)
            if card is not None and action in ("remove", "transform"):
                st.deck.cards.remove(card)
            elif card is not None and action == "upgrade":
                card.name += "+"
        st.save()
        return True

    def count_grid_try(self, what: str) -> None:
        """Give up on a card grid that does not go away."""
        floor = self.state.floor
        self.grid_tries = (floor, what, self.grid_tries[2] + 1 if self.grid_tries[:2] == (floor, what) else 1)
        if self.grid_tries[2] > 8:
            self.grid_tries, self.grid_pick = (-1, "", 0), None
            raise Stuck(f"the '{what}' screen did not go away")

    def choose_on_grid(self, name: str, what: str) -> bool:
        """Click a card on the grid and see that the game shows that card as the chosen one. The list may not
        stand where it was read (a Taunt's old place held a Defend, which got the upgrade), so the card is looked
        for again, scrolling up from the last page (and down again from the top). False: nothing is confirmed."""
        self.count_grid_try(what)
        wrong, way, last = 0, 2, None
        for _ in range(16):
            self.move(*shopread.PARK)
            pause(0.4)
            lines, W, H = self.read(self.frame())
            cards = read_grid(lines, W, H)
            card = next((c for c in cards if c.y < 0.85 and same_card(c.name, name)), None)
            if card is None:
                seen = [(clean_name(c.name), round(c.y, 1)) for c in cards]
                if seen == last:  # it did not move: an end of the list
                    way = -way
                last = seen
                self.guard()
                inputs.move(self.win, 0.5, 0.6)
                inputs.wheel(self.win, way)
                self.remember_pointer()
                pause(0.6)
                continue
            self.guard()
            inputs.click(self.win, card.x, card.y)
            self.remember_pointer()
            self.move(*shopread.PARK)
            pause(1.0)
            img = self.settled_frame()
            lines, W, H = self.read(img)
            shown = preview_names(lines, W, H)
            if shown and same_card(shown[0], name):
                return True
            self.save_shot(img, "grid_wrong")
            self.say(f"  {what}: the game shows {shown[0] if shown else 'no card'} as chosen, not {name}")
            if shown:
                self.guard()
                inputs.click(self.win, *shopread.BACK)
                self.remember_pointer()
                pause(1.0)
            wrong += 1
            if wrong >= 2:
                break
        self.say(f"  {what}: {name} could not be chosen; nothing confirmed")
        return False

    def pile_pick_step(self, img, lines, W, H, prompt: str) -> bool:
        """A card's effect asks for one card from a pile, shown in a row ("Choose a card to put on top of your
        Draw Pile." after Headbutt). The card being played is shown dimmed beside them and is left out."""
        offers = read_card_choice(lines, W, H)
        if not offers:
            return False

        def lit(o):  # mean brightness of the card's picture: the dimmed card being played is much darker
            x0, x1 = int((o.x - 0.05) * W), int((o.x + 0.05) * W)
            y0, y1 = int((o.y + 0.04) * H), int((o.y + 0.2) * H)
            return float(cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).mean())

        light = [lit(o) for o in offers]
        top = max(light)
        offers = [o for o, v in zip(offers, light) if v > 0.6 * top] + last_row(lines, offers, W, H)
        names = [clean_name(o.name) if clean_name(o.name) != "Unknown card" else o.name for o in offers]
        if cx.available():
            names = [cx.proper_name(n) for n in names]
        self.say(f"pile choice: {prompt} -> {', '.join(names)}")
        from .builds import tier_value
        fallback = max(range(len(names)), key=lambda i: tier_value(names[i]) or 0.0)
        pick, reason, source = fallback, "highest-rated card", "rules"
        if self.use_llm and len(names) > 1:
            c = read_combat(lines, W, H)
            if c is not None:
                pick, reason, source = decide_pile_pick(prompt, names, c, list(self.name_cache.values()), fallback,
                                                        notes=self.state.notes.fight_lines())
        self.say(f"  {source}: {names[pick]} ({reason})")
        self.log(kind="pile_pick", prompt=prompt, cards=names, pick=names[pick], source=source, reason=reason)
        if not self.play:
            return False
        o = offers[pick]
        self.guard()
        inputs.click(self.win, o.x, min(o.y + 0.12, 0.92))  # above the prompt, on a card cut off at the bottom
        self.remember_pointer()
        self.move(*REST)
        pause(1.0)
        return True

    def fight_build_plan(self) -> str:
        """The committed build's "In fights" lines (a few lines, so fight decisions stay fast); none while flexible."""
        b = committed_build(self.state.build, self.state.build_floor)
        return cx.build_section(b, "In fights") if b else ""

    def monster_powers(self, e) -> list[str]:
        """The powers this enemy starts with, from the monster data (its name is read once per fight)."""
        if not cx.available():
            return []
        name = self.name_cache.get((round(e.x, 2), e.max_hp), "")
        m = cx.monster(name) if name else None
        return [p.get("power") for p in (m or {}).get("starting_powers") or [] if isinstance(p, dict) and p.get("power")]

    def not_its_own(self, e) -> frozenset:
        """The powers this enemy cannot have: those of the player's cards, and those that other monsters start with, unless it
        starts with them too, gets them from a move, or a tooltip has named them."""
        name = self.name_cache.get((round(e.x, 2), e.max_hp), "")
        m = cx.monster(name) if name and cx.available() else None
        own = {p for x, p in self.told_powers if abs(x - e.x) < 0.02}
        if m:
            own |= set(self.monster_powers(e)) | {q.get("power") for v in m.get("moves") or [] for q in v.get("effects") or []
                                                  if isinstance(q, dict)}
        return (NOT_FOES | (cx.starting_powers() if m else frozenset())) - own - COMMON

    def power_amounts(self, e) -> list[tuple[str, int]]:
        """(name, amount) of the powers this enemy starts with."""
        name = self.name_cache.get((round(e.x, 2), e.max_hp), "")
        m = cx.monster(name) if name and cx.available() else None
        return [(p["power"], p.get("amount")) for p in (m or {}).get("starting_powers") or []
                if isinstance(p, dict) and p.get("power")]

    def read_ahead(self, img, before: Combat, hits: bool) -> None:
        """While the screen is read after a card: begin the reads that the next look needs from the same picture."""
        if not ideas.on("ahead"):
            return
        self.ahead = self.ahead or Ahead(self.ocr)
        H, W = img.shape[:2]
        regions = [(strip_region(before.player_x), 3.0)]
        if hits and before.enemies:  # their numbers are read again only if something can have changed
            regions.insert(0, (intents_region(before.enemies), 2.0))
        self.ahead.start(img, [((int(x0 * W), int(x1 * W), int(y0 * H), int(y1 * H)), scale)
                               for (x0, x1, y0, y1), scale in regions])

    def card_was_played(self, before: Combat, hits: bool = True) -> bool:
        """After a drag: did energy drop or the hand shrink? (A missed drop sends the card back.)"""
        img = self.settled_frame(timeout=2.5)
        self.read_ahead(img, before, hits)
        lines, W, H = self.read(img)
        self.reuse = (time.time(), img, lines, W, H)  # the next step starts from this read
        if screen_kind(lines, W, H) != "combat":
            return True  # the fight ended or a choice opened
        after = read_combat(lines, W, H)
        if after is None:
            return True
        if after.energy != before.energy or len(after.hand) < len(before.hand):
            return True
        if [e.hp for e in after.enemies] != [e.hp for e in before.enemies] or after.block > before.block:
            return True
        # A 0-cost card that draws (Battle Trance) changes neither energy nor hand size: the hand's cards
        # changing counts too (a missed drop puts the same card back).
        names = lambda c: sorted(x.name.rstrip("+t1il") for x in c.hand)
        return names(after) != names(before)

    # ---------- potions
    def read_potion(self, slot: int):
        """Hover a belt slot and read its tooltip."""
        x = slot_x(slot)
        x0, x1, y0, y1 = region = (x - 0.03, x + 0.32, 0.07, 0.26)
        self.move(x, pots.SLOT_Y)
        img = self.hover_wait(region, timeout=0.8, min_wait=0.15)
        H, W = img.shape[:2]
        lines = self.ocr.read(img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)])
        name, text = shopread.read_tooltip(lines, H)
        return make_potion(slot, name, text) if name and text else from_tooltip(slot, join_text(lines, H))

    def fight_belt(self, img) -> list:
        """The potions held. Their tooltips are read once, at the start of the fight; after that only the icons
        are looked at, and a slot is hovered again only if a potion appeared in it (or its text was not read)."""
        if not belt_visible(img, self.state.ascension):  # covered or dimmed: what was read still holds
            return list((self.belt or {}).values())
        filled = filled_slots(img, self.state.ascension)
        new_fight = self.belt is None
        if new_fight:
            self.belt, self.belt_tries, self.potion_nudges = {}, {}, set()
        self.belt = {i: p for i, p in self.belt.items() if i in filled}
        looked = False
        for i in filled:
            if (i not in self.belt or not self.belt[i].text) and self.belt_tries.get(i, 0) < 2:
                self.belt_tries[i] = self.belt_tries.get(i, 0) + 1
                self.belt[i] = self.read_potion(i)
                looked = True
        if looked:
            self.move(*REST)
        if new_fight or looked:
            self.say(f"  potions ({len(filled)}/{belt_slots(img, self.state.ascension)}): "
                     + ("; ".join(f"{p.name} ({p.text})" if p.text else "one not read" for p in self.belt.values())
                        or "none"))
        return list(self.belt.values())

    def fight_kind(self, c: Combat) -> str:
        """"boss", "elite" or "normal": from the enemies' names, else from the room chosen on the map."""
        types = {(cx.monster(n) or {}).get("type") for n in self.name_cache.values() if n} if cx.available() else set()
        for kind in ("boss", "elite"):
            if kind in types:
                return kind
        if types - {None}:
            return "normal"
        if any(e.max_hp >= BOSS_HP for e in c.enemies):
            return "boss"  # not in the monster list: Aeonglass (512 HP) passed for a normal fight, both potions unused (run 16)
        return self.last_room if self.last_room in ("boss", "elite") else "normal"

    def potion_menu(self) -> dict[str, tuple[float, float]]:
        """The buttons of an open potion menu: {"throw" or "drink" or "discard": point}."""
        return {t.lower(): (fx, fy) for t, fx, fy in self.crop_read(self.frame(), 0.2, 0.65, 0.12, 0.33, 1.0)
                if t.lower() in ("throw", "drink", "use", "discard")}

    def slot_emptied(self, slot: int) -> bool:
        for _ in range(3):
            pause(0.4)
            img = self.frame()
            if belt_visible(img, self.state.ascension) and slot not in filled_slots(img, self.state.ascension):
                return True
        return False

    def use_potion(self, c: Combat, p, target: int | None, why: str, source: str) -> bool:
        """Throw or drink it. False (and it is left alone for this fight) if the game does not take it."""
        aim = "" if target is None else f" -> enemy {target + 1}"
        self.say(f"  using potion: {p.name}{aim} ({why}) [{source}]")
        self.log(kind="potion", potion=p.name, text=p.text, why=why, target=target, source=source, turn=c.turn,
                 fight=self.fight_kind(c), hp=c.hp)
        self.guard()
        inputs.click(self.win, p.x, pots.SLOT_Y)
        self.remember_pointer()
        pause(0.5)
        menu = self.potion_menu()
        button = next((menu[b] for b in ("throw", "drink", "use") if b in menu), None)
        used = False
        if button is None and "discard" in menu and menu["discard"][1] < 0.22:
            self.say("  the menu offers only Discard; left alone")
        else:
            self.guard()
            inputs.click(self.win, *(button or p.use_point))
            self.remember_pointer()
            pause(0.5)
            if target is not None:
                self.guard()
                inputs.click(self.win, *c.enemies[target].body_point)
                self.remember_pointer()
            self.move(*REST)
            used = self.slot_emptied(p.slot)
            alive = [e for e in c.enemies if e.hp > 0]
            if not used and target is None and "throw" in menu and alive:
                self.guard()  # thrown at one enemy after all: it waits for the target
                inputs.click(self.win, *min(alive, key=lambda e: e.hp).body_point)
                self.remember_pointer()
                self.move(*REST)
                used = self.slot_emptied(p.slot)
        if not used and p.opens_choice and not belt_visible(self.frame(), self.state.ascension):
            used = True  # its cards are up and cover the belt
        self.intent_read = None  # Weak, Strength or damage: read the numbers again
        if used:
            self.live.played()
            self.watch.aimed(c, target, p.effects)
            self.watch.drunk(p.name)
        self.slot_cache.clear()
        if not used:
            if self.potion_menu():  # only then: with no menu open, Esc would pause the game
                inputs.key(self.win, "esc")
            self.save_shot(self.frame(), "potion_failed")
            self.say(f"  {p.name} was not used; left alone for this fight")
            self.log(kind="potion_failed", potion=p.name)
            self.live.refused()
            p.failed = True
            return False
        self.state.notes.played(c.turn, p.name + aim)
        self.state.save()
        self.belt.pop(p.slot, None)
        self.belt_tries.pop(p.slot, None)
        if p.opens_choice:
            self.choice_until = time.time() + 15
        return True

    def fight_choice_lines(self, lines, W, H):
        """The lines of a "choose 1 of 3 cards" screen over a fight (Power Potion), or None. Its title is put in
        if a potion just opened it and only the cards were read."""
        if any(re.fullmatch(r"choose\s*a\s*card\W*", l.text.strip(), re.I) for l in lines):
            return lines
        titled = any(IN_HAND.search(l.text) and l.center[1] / H > 0.9 for l in lines)
        kinds = sorted((l.center[0] / W, l.center[1] / H) for l in lines
                       if l.text.strip().lower() in KIND_WORDS and 0.3 < l.center[1] / H < 0.75)
        # Hellraiser plays a drawn Seeker Strike by itself, so nothing announces its cards, and once they were taken for an
        # event (2026-12-29). Three cards side by side around the middle are enough while a fight is on.
        three = (self.fighting and len(kinds) == 3 and abs(kinds[1][0] - 0.5) < 0.03
                 and abs(kinds[0][0] + kinds[2][0] - 1) < 0.04 and 0.1 < kinds[1][0] - kinds[0][0] < 0.25)
        if titled or three or time.time() < self.choice_until:
            rows = [y for _, y in kinds]
            if len(rows) >= 2 and max(rows) - min(rows) < 0.05:
                return lines + [Line("Choose a Card", (int(0.45 * W), int(0.2 * H), int(0.1 * W), 20), 1.0)]
        return None

    def fight_card_step(self, img, lines, W, H) -> None:
        """Pick one of the cards a potion (or a card) offers in a fight. It goes to the hand, not to the deck."""
        if self.choice_tries >= 5:
            self.choice_tries = 0
            raise Stuck("the card choice in the fight did not go away")
        if self.choice_tries == 0:
            self.save_shot(img, "fight_choice")  # to check the layout
        self.choice_tries += 1
        offers = read_card_choice(lines, W, H)
        if len(offers) < 2 and self.choice_tries < 3:
            self.say("fight choice: the cards were not read; looking again")
            pause(0.6)
            return
        if offers:
            names = [cx.proper_name(clean_name(o.name)) if cx.available() else clean_name(o.name) for o in offers]
            names = [o.name if n == "Unknown card" else n for n, o in zip(names, offers)]
            from .builds import tier_value
            best = max(range(len(names)), key=lambda i: tier_value(names[i]) or 0.0)
            pick, reason, source = best, "highest-rated card", "rules"
            c = self.last_fight
            if self.use_llm and len(names) > 1 and c is not None:
                what = ("The enemy makes you choose one of these curses. It works against you every turn until the fight is "
                        "over. Pick the one that hurts this deck least over the whole fight." if set(names) <= FOE_CURSES else
                        "Choose one of these cards to add to your Hand now, for this fight only. (It is usually free to play "
                        "this turn.) Pick the one that helps most right now.")
                pick, reason, source = decide_pile_pick(what, names, c, list(self.name_cache.values()), best,
                    {n: o.text for n, o in zip(names, offers)}, self.state.notes.fight_lines())
            self.say(f"fight choice: {', '.join(names)}; {source}: {names[pick]} ({reason})")
            self.log(kind="fight_choice", cards=names, pick=names[pick], source=source, reason=reason)
            self.watch.chosen = names[pick]
            if self.end_clicks[1]:
                # The clicks on End Turn went nowhere if a card of the bot's opened this, or if they had to be repeated. If not,
                # the turn did end, and this belongs to the next: Hellraiser played a drawn Seeker Strike (2026-12-29).
                read = [int(m.group(1)) for l in lines if l.center[0] / W > 0.8
                        and (m := re.match(r"(?:End\s*)?Turn\s*(\d+)", l.text.strip(), re.I))]
                if time.time() < self.choice_until and (self.watch.turn or 0) + 1 not in read:
                    self.watch.ended = None
                self.end_clicks = (None, 0)
            point = offers[pick].x, offers[pick].y + 0.12
        else:
            self.say("fight choice: the cards were not read; taking the middle one")
            self.log(kind="fight_choice", cards=[], pick="middle", source="rules", reason="not read")
            point = 0.5, 0.5
        self.guard()
        inputs.click(self.win, *point)
        self.remember_pointer()
        self.move(*REST)
        pause(1.0)

    def swap_potion(self, row, W, H) -> bool:
        """A potion reward that does not fit the full belt: throw out a held one if the new one is better.
        True if a slot was freed."""
        fy = row.center[1] / H
        x0, x1, y0, y1 = region = (0.2, 0.385, max(0.0, fy - 0.06), min(1.0, fy + 0.2))
        self.move(row.center[0] / W, fy)
        img = self.hover_wait(region, timeout=1.0, min_wait=0.3)
        name, text = shopread.read_tooltip(self.ocr.read(img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]), H)
        if not (name and text and difflib.SequenceMatcher(None, name.lower(), row.text.lower()).ratio() > 0.6):
            self.say(f"  {row.text}: its tooltip was not read; left")
            return False
        new = make_potion(-1, name, text)
        held = [self.read_potion(i) for i in filled_slots(img, self.state.ascension)]
        self.move(*REST)
        fallback = weakest_to_replace(new, held)
        st = self.state
        out, reason, source = fallback, "the rules' choice", "rules"
        if self.use_llm:
            out, reason, source = decide_swap(new, held, st.hp or 1, st.max_hp or 1, st.floor, st.build, fallback,
                                              st.notes.run_lines())
        self.say(f"  belt full, {name} offered: " + (f"throwing out {held[out].name}" if out is not None else "leaving it")
                 + f" ({reason}) [{source}]")
        self.log(kind="potion_swap", new=name, text=text, held=[p.name for p in held], source=source, reason=reason,
                 out=None if out is None else held[out].name, floor=st.floor)
        if out is None:
            return False
        self.guard()
        inputs.click(self.win, held[out].x, pots.SLOT_Y)
        self.remember_pointer()
        pause(0.5)
        menu = self.potion_menu()
        if "discard" not in menu:
            self.save_shot(self.frame(), "potion_failed")
            self.say("  no Discard button read; belt left as it is")
            if menu:
                inputs.key(self.win, "esc")
            return False
        self.guard()
        inputs.click(self.win, *menu["discard"])
        self.remember_pointer()
        self.move(*REST)
        if self.slot_emptied(held[out].slot):
            return True
        self.save_shot(self.frame(), "potion_failed")
        self.say("  the potion was not thrown out; belt left as it is")
        return False

    def enemy_names(self, c: Combat) -> list[str]:
        """Each enemy's name, read once per fight by hovering it (the name shows under its health bar)."""
        names = []
        for e in c.enemies:
            key = (round(e.x, 2), e.max_hp)
            if key not in self.name_cache and self.play:
                self.move(*e.body_point)
                img = self.hover_wait((max(0, e.x - 0.12), min(1, e.x + 0.12), e.y - 0.02, e.y + 0.07), timeout=0.7)
                H, W = img.shape[:2]
                x0, x1 = max(0, e.x - 0.12), min(1, e.x + 0.12)
                lines = self.ocr.read(img[int((e.y + 0.008) * H):int((e.y + 0.06) * H), int(x0 * W):int(x1 * W)])
                words = " ".join(l.text for l in sorted(lines, key=lambda l: (l.center[1], l.box[0]))
                                 if re.search(r"[A-Za-z]{3}", l.text)).split()
                # Tooltip words can come first or last: see known_ending.
                name = known_ending(words)
                self.name_cache[key] = name if cx.monster(name) else name  # kept even if unknown: still useful
                if name:
                    self.say(f"  enemy: {name}" + ("" if cx.monster(name) else " (not in the monster list)"))
            names.append(self.name_cache.get(key, ""))
        if self.play:
            self.move(*REST)
        return names

    def free_memory(self):
        done = llm.free_memory()
        if done:
            self.say("  " + done)

    def fix_signs(self, c: Combat) -> None:
        """Give a Strength or Dexterity below 0 its minus: Qwen4 once counted on 21 block when its cards gave 9."""
        for name, attr, less in (("Dexterity", "block", "Frail"), ("Strength", "damage", "Weak")):
            n = c.statuses.get(name, 0)
            if n <= 0:
                self.minus.pop(name, None)
                continue
            pairs = []
            for card in c.hand:
                known = cx.card(card.name) if cx.available() else None
                base = getattr(parse(known.get("text_upgraded" if card.name.endswith("+") else "text") or "",
                                     str(known.get("type", "")).title()), attr) if known else 0
                if base and card.effects:
                    pairs.append((getattr(card.effects, attr), base))
            if name == "Strength" and less not in c.statuses:
                n = c.statuses[name] = doubled_digit(n, pairs)
            found = is_minus(n, pairs, 0.75 if less in c.statuses else 1.0)
            if found is None and c.tender and name == "Dexterity" and self.watch.cards:
                found = n == self.watch.cards  # Tender took it below 0, and no block card in hand shows it
            if found is not None:
                self.minus[name] = found
            if self.minus.get(name):
                c.statuses[name] = -n

    def watch_giant(self, c: Combat, names: list[str]) -> list[str]:
        """Remember the Waterfall Giant's Steam Eruption; once it is at 0 HP, put it back into the fight as the
        explosion to block (see giant.py). Returns the enemies' names."""
        for e, name in zip(c.enemies, names):
            if name == giant.NAME and 0 < e.hp and e.max_hp < giant.STAND_IN_HP:
                self.eruption.see(e, c.turn, self.state.ascension or 0)
        e = self.eruption.stand_in(c)
        if e is None:
            return names
        if not self.eruption.warned:
            self.eruption.warned = True
            self.fight_queue = None  # planned against a living enemy
            self.say(f"  {giant.NAME} is at 0 HP: it explodes for {self.eruption.steam} after turn {self.eruption.alive_turn + 1}")
        c.enemies = [e]
        self.name_cache[(round(e.x, 2), e.max_hp)] = giant.NAME
        return [giant.NAME]

    def look_again(self, img, c: Combat, i: int, two: bool = False) -> bool | None:
        """An enemy whose pattern says attack, but no number was read: look and hover once more where its intent was
        shown before. True: an attack was read now; False: it does something else; None: still not known.
        two: the move expected is an attack and something else, so the tooltip of the something else proves nothing."""
        e = c.enemies[i]
        self.move(*REST)
        pause(0.4)
        img = self.frame()
        e.intent_pos, e.intent_damage, e.intent_hits, e.intent_attack = None, 0, 1, None
        assign_intents([e], self.crop_read(img, max(0, e.x - 0.12), min(1, e.x + 0.12), 0.12, 0.665, 3.0))
        if e.intent_pos is not None and red_icon(img, *e.intent_pos):
            e.intent_attack = True
            return True
        e.intent_pos, e.intent_damage, e.intent_hits = None, 0, 1
        place = self.intent_places.get((round(e.x, 2), e.max_hp))
        if place is None:
            return None
        nx, ny = place
        text = self.tooltip(nx + 0.007, ny - 0.015, around_intent(nx, ny))
        attack, dmg, hits = parse_intent_tooltip(text)
        self.log(kind="look_again", turn=c.turn, tooltip=text, attack=attack, two=two)
        self.move(*REST)
        if attack is False and two and re.search(r"\bintends?\b", text, re.I):  # Aeonglass's shield (run 21): 25 came
            return None
        if attack and dmg:
            e.intent_damage, e.intent_hits, e.intent_attack = dmg, hits, True
            return True
        return False if attack is False else None

    def check_patterns(self, img, c: Combat, names: list[str]) -> None:
        """Compare the attacks read with the enemies' known order of moves. One that should attack and shows no number is
        looked at again; if that does not settle it, the expected attack counts, so that the turn is blocked."""
        if not (self.play and ideas.on("patterns") and cx.available() and names):
            return

        def seen() -> list[Seen]:
            out = []
            for i, e in enumerate(c.enemies):
                m = cx.monster(names[i]) if i < len(names) and names[i] else None
                known = m["name"] if m and giant.ERUPTING not in e.statuses else ""
                sure_no = (c.turn, round(e.x, 2), "no") in self.doubts_checked
                out.append(Seen(known, e.max_hp, e.hp, e.intent_damage if e.incoming else 0, e.intent_hits,
                                e.statuses.get("Strength", 0) + e.statuses.get("Vigor", 0), sure_no, e.x, e.stunned))
            return out
        for e in c.enemies:
            if e.intent_pos is not None and e.incoming:
                self.intent_places[(round(e.x, 2), e.max_hp)] = e.intent_pos
        doubts = self.foresight.look(c.turn, seen(), c.hp, c.block)
        for i, d in doubts.items():
            e = c.enemies[i]
            if d.source == "digit":
                self.say(f"  {names[i]}: {e.intent_damage} was read, but its move shows {d.damage}: a digit was lost")
                self.log(kind="lost_digit", where="moves", turn=c.turn, enemy=names[i], read=e.intent_damage, counted=d.damage,
                         text=e.intent_text[:120])
                e.intent_damage = d.damage
            if d.source == "stun":
                self.say(f"  {names[i]}: {e.intent_damage} was read, but after its stunned turn comes {d.move}, which is no attack")
                self.log(kind="no_attack", turn=c.turn, enemy=names[i], move=d.move, read=e.incoming, text=e.intent_text[:120])
                e.intent_damage, e.intent_hits, e.intent_attack = 0, 1, False
        doubts = {i: d for i, d in doubts.items() if d.source not in ("digit", "stun")}
        fresh = [i for i in doubts if (c.turn, round(c.enemies[i].x, 2)) not in self.doubts_checked]
        for i in fresh:
            e, d = c.enemies[i], doubts[i]
            self.doubts_checked.add((c.turn, round(e.x, 2)))
            found = self.look_again(img, c, i, self.foresight.two_things(i))
            if found is False:
                self.doubts_checked.add((c.turn, round(e.x, 2), "no"))
            self.say(f"  {names[i]} should attack now ({d.move}, {d.damage}"
                     + (f"x{d.hits}" if d.hits > 1 else "") + ") but no attack was read; looked again: "
                     + (f"it attacks for {e.incoming}" if found else "it does something else" if found is False
                        else "still nothing, so the attack counts"))
            self.log(kind="doubt", turn=c.turn, enemy=names[i], move=d.move, source=d.source, expected=d.damage * d.hits,
                     found=found, read=e.incoming)
        if fresh:
            doubts = self.foresight.look(c.turn, seen(), c.hp, c.block)
        for i, d in doubts.items():
            e = c.enemies[i]
            e.intent_damage, e.intent_hits, e.intent_attack = d.damage, d.hits, True
            e.doubt = (f"its number was read as {d.damage} earlier this turn" if d.source == "turn"
                       else f"its order of moves says {d.move} ({d.damage}" + (f" x{d.hits}" if d.hits > 1 else "") + ")")
        for i, e in enumerate(c.enemies):
            e.coming = self.foresight.coming(i) if e.hp > 0 else ""
            e.after_stun = self.foresight.after_stun(i) if e.hp > 0 else ""

    def nobody_there(self, c: Combat) -> bool:
        """The fight goes on, but no living enemy was read: look again, and then count on those of the last look. (A
        Bowlbug with 4 HP was missed in run 8, and the bot ended its turn with the cards for it in hand.)"""
        if any(e.hp > 0 for e in c.enemies) or giant.NAME in self.name_cache.values():
            self.blind = 0
            return False
        self.blind += 1
        if self.blind <= 3:
            pause(0.6)
            return True
        before = self.last_fight
        up = [e for e in before.enemies if e.statuses.get("Adaptable")] if before is not None and self.fighting else []
        if up and before.turn == c.turn:  # the Test Subject between two lives: it stands up after this turn
            c.enemies = c.enemies or [Enemy(0, e.max_hp, e.x, e.y) for e in up]
            self.say("  it is down and will come back stronger: the rest of the turn is free for Powers")
            return False
        if not c.enemies and before is not None and self.fighting and before.turn in (c.turn, c.turn - 1):
            c.enemies = [Enemy(e.hp, e.max_hp, e.x, e.y) for e in before.enemies if e.hp > 0]
            self.say(f"  no enemy was read; counting on {len(c.enemies)} from the last look")
        return False

    # ---------- combat
    def combat_step(self, img, lines, W, H) -> bool:
        """One decision in combat. Returns True if the bot acted (so the screen will change)."""
        c = read_combat(lines, W, H)
        if c is None:
            return False
        if self.play and self.nobody_there(c):
            return False
        self.live.as_read(c)
        wrong = self.watch.see(c)
        if wrong is not None:
            self.say(f"  the turn number was read as {wrong}; it is turn {c.turn}")
        if self.play:
            if self.watch.stands_still(c):
                self.fight_queue = None
                raise Stuck("three cards in a row were played without costing energy: a choice may be open")
            read, found = c.block, self.watch.own_block(c)
            if found == "again":
                return False
            if found:
                self.say(f"  own block was read as {read}, twice; by counting it is {c.block}")
                self.log(kind="block_counted", turn=c.turn, read=read, block=c.block)
                self.save_shot(img, "block_misread")
        c.double_in, c.double_every = self.watch.doubles_in(self.relics)
        # Names clipped by OCR ("Pommel Stril") are put right from the tracked deck, "+" read as "t" too.
        known = {d.name for d in self.state.deck.cards}
        for card in c.hand:
            cleaned = clean_name(card.name)
            if cleaned != "Unknown card":
                card.name = cleaned
            if cx.available():
                card.name = cx.proper_name(card.name)
            if card.name not in known and not (cx.available() and cx.card(card.name) and
                                               cx.proper_name(card.name) == card.name):
                match = difflib.get_close_matches(card.name, known, n=1, cutoff=0.75)
                if match:
                    card.name = match[0]
        self.name_upgrades(c, img)
        self.live.fight(c, img)
        over = self.play and self.turn_is_over(c)
        if over and self.fewer_than_left(c):
            over = False
            if self.over_doubted != (c.turn, self.watch.cards):  # once more with a fresh read, then the long way
                self.over_doubted = (c.turn, self.watch.cards)
                self.say(f"  energy {c.energy} and {len(c.hand)} card(s) are less than should be left: looking again")
                pause(0.3)
                return False
        if over:
            names = [self.name_cache.get((round(e.x, 2), e.max_hp), "") for e in c.enemies]
            self.watch.traits(c, [cx.monster(n) if n and cx.available() else None for n in names], self.state.ascension or 0)
            self.say(c.summary())
            self.say("  nothing left to play: end turn")
            self.log(kind="turn_over", turn=c.turn, state=c.summary())
            self.live.turn_options(c, img, left=True)
            self.live.piles(img, len(c.hand))
            self.live.card_made(c, None)
            self.end_turn(c)
            return True
        t0 = time.time()
        names: list[str] = []
        if self.play and self.use_llm:
            names = self.enemy_names(c)  # once per fight (cached); also names status icons from the monster data
        self.enrich(img, c)
        self.reread_intents(c)
        names = self.watch_giant(c, names)
        monsters = [cx.monster(n) if n and cx.available() else None for n in names]
        self.live.as_read(c, icons=True)
        self.watch.traits(c, monsters, self.state.ascension or 0, [
            self.foresight.walled(c.turn, n, e.max_hp, e.x) for n, e in zip(names, c.enemies)])
        self.watch.look(c)
        self.watch.rage_left(c)
        self.check_patterns(img, c, names)
        for p, n in self.foresight.given():
            if p == "Ringing":  # one card this turn, also where its icon was not read
                c.statuses.setdefault(p, n)
        for i in self.watch.sleepers(c):
            self.say(f"  enemy {i + 1} is still asleep, by counting: {c.enemies[i].statuses['Asleep']} turn(s)")
        self.watch.reattach(c, monsters)
        self.watch.skittish(c, monsters)
        self.watch.slippery(c, monsters)
        self.watch.remember_smoggy(c, monsters)
        saved = {d.name: (d.kind, d.text) for d in self.state.deck.cards}
        costs = {d.name: d.cost for d in self.state.deck.cards if d.cost is not None}
        self.recheck_texts(c)
        for card in c.hand:
            kind, text = self.card_text(c, card)
            card.effects = effects_for(card.name, text, kind, saved)
            known = cx.card(card.name) if cx.available() else None
            if known:
                fill_from_known(card.effects, known.get("text_upgraded" if card.name.endswith("+") else "text") or "",
                                str(known.get("type", "")).title())
            if (known and str(known.get("cost")).upper() == "X") or re.search(r"\bX\s*times\b", text or ""):
                card.x_cost = True  # Whirlwind: spends all energy, hits once per energy
            if card.cost is None and card.name in costs:
                card.cost = costs[card.name]
            if (c.turn, card.name) in self.blocked:
                card.effects.unplayable = True
        self.watch.mark(c, [cx.monster(n) if n and cx.available() else None for n in names],
                        [parse(d.get("text_upgraded" if x.name.endswith("+") else "text") or "",
                               str(d.get("type", "")).title()).block
                         if cx.available() and (d := cx.card(x.name)) else 0 for x in c.hand])
        self.watch.remember_sloth(c)
        self.watch.retains(c)
        self.watch.chains(c)
        self.fix_signs(c)
        if came_back(self.last_fight if self.fighting else None, self.watch.at_end, c) and "Lizard Tail" in self.relics_left():
            self.state.used_up.append("Lizard Tail")
            self.state.save()
            self.say("  Lizard Tail has saved the run; it works only once, so it does not count any more")
        if ideas.on("relics"):
            c.relics = relic_rules(self.relics)
        c.attacks, c.skills = self.watch.kinds["Attack"], self.watch.kinds["Skill"]
        c.played, c.powers = self.watch.cards, self.watch.powers
        c.exhausted, c.rage = self.watch.exhausted, self.watch.rage
        c.ashes, c.hurt = self.watch.ashes, self.watch.hurt
        c.sheltered, c.reflect = self.watch.sheltered, self.watch.reflect
        if self.play and c.hand:
            self.move(*REST)
            pause(0.1)
        self.lap("details", time.time() - t0)
        if ideas.on("digits") and self.play:
            self.shadow = self.shadow or Shadow(self.log, self.save_shot)
            self.shadow.look(img, self.last_two[0] if self.last_two and self.last_two[1] is img else None, c)
        must = must_first(c) if (c.turn, "Enthralled") not in self.blocked else None  # blocked: it did not go, so as before
        options: list = []
        plan = plan_turn(c, options)
        self.say(c.summary())
        self.say("  simulator: " + describe(c, plan))
        unknown = [x.name for x in c.hand if x.effects and not x.effects.known]
        if unknown:
            self.say(f"  not understood (left out): {', '.join(sorted(set(unknown)))}")
        self.log(kind="combat", floor=self.state.floor, state=c.summary(), plan=describe(c, plan), score=round(plan.score, 2),
                 cards={x.name: x.effects.text for x in c.hand if x.effects}, play=self.play)
        if not self.play:
            if self.use_llm:  # advise mode: show what the LLM would play, touch nothing
                ch = decide_fight(c, options, [], [], plan)
                what = "end turn" if ch.action is None else c.hand[ch.action.card].name + (
                    f" -> enemy {ch.action.target + 1}" if ch.action.target is not None else "")
                self.say(f"  LLM would play: {what} ({ch.reason}) [{llm.last['seconds']:.1f}s]")
            return False
        self.fighting, self.last_fight = True, c
        self.live.details(c, img, names, self.fight_kind(c), self.foresight)
        self.state.notes.see_fight(c, names, self.state.floor, self.fight_kind(c))
        self.state.save()
        belt = self.fight_belt(img)
        spend = spend_reason(self.fight_kind(c), len(belt), belt_slots(img, self.state.ascension), hp_cost(plan), c.hp)
        potions = [p for p in belt if p.usable] if spend else []  # an empty belt, or nothing to spend them on: no question
        self.live.turn_options(c, img, [p for p in belt if p.usable])
        self.live.piles(img, len(c.hand))
        if potions:
            incoming = sum(e.incoming for e in c.enemies if e.hp > 0) + c.gas
            rule = choose_potion(potions, spend, incoming, plan.block_after, c.hp, c.max_hp, [e.hp for e in c.enemies],
                                 sum(h.effects.end_hurt + h.effects.end_loss for h in c.hand if h.effects))
            if not self.use_llm and rule.potion is not None:
                self.live.potion_made(c, rule.potion, rule.target, rule.why, "rules")
                self.use_potion(c, rule.potion, rule.target, rule.why, "rules")
                return True
        self.pending_play = {c.hand[a.card].name for a in plan.actions[1:]}
        first = Action(must, None) if must is not None else plan.actions[0] if plan.actions else None
        t0 = time.time()
        if self.use_llm:
            # The LLM plans the whole turn once. While the hand is just the last hand minus the card played,
            # its next play is used as is; a newly drawn card (or a plan that no longer fits) asks again,
            # naming only the new cards.
            hand_now = Counter(x.name.rstrip("+") for x in c.hand)
            q = self.fight_queue
            new_cards: list[str] = []
            queued = None
            if spend == "emergency" and potions and q and not q["potions"]:
                q = None  # planned without the potions, which are needed now
            if q and q["turn"] == c.turn:
                new_cards = sorted((hand_now - q["expect"]).elements())
                if not new_cards and q["rest"]:
                    step = moved_target(q["rest"][0], q["foes"], c)  # None: its enemy was not read, or fell
                    if isinstance(step, PotionStep):
                        p = match_potion(step.name, potions)
                        queued = PotionStep(p.name, potion_target(p, c, step.target)) if p else None
                    elif step is not None:
                        queued = next_queued(c, step)
                    e = c.hand[queued.card].effects if isinstance(queued, Action) else None
                    if (e is not None and e.block and not (e.damage or e.draw or e.energy or e.strength)
                            and c.block >= c.coming):
                        queued = None  # block already covers it: ask again rather than waste the card
            if must is not None:
                queued, beside = None, {}
                ch = FightChoice(Action(must, None), "Enthralled has to be played before any other card", "rules")
                llm.last.update(seconds=0.0, error="", tokens=0, wrote=0, first=0.0, load=0.0, asked=0, thought=0)
            elif not potions and any(h.name.rstrip("+") == "Enthralled" and h.effects and h.effects.unplayable for h in c.hand) \
                    and (c.turn, "Enthralled") not in self.blocked:
                queued, beside = None, {}
                ch = FightChoice(None, "Enthralled has to go first and there is not enough energy for it", "rules")
                llm.last.update(seconds=0.0, error="", tokens=0, wrote=0, first=0.0, load=0.0, asked=0, thought=0)
            elif isinstance(queued, PotionStep):
                ch = FightChoice(None, "following the plan: " + q["reason"], "llm plan", q["rest"][1:], queued)
            elif queued is not None:
                ch = FightChoice(queued, "following the plan: " + q["reason"], "llm plan", q["rest"][1:])
            else:
                if giant.NAME not in names:
                    names = self.enemy_names(c)
                if ideas.on("lookahead") and cx.available():
                    t1 = time.time()
                    now, before = plan, options
                    options = lookahead.ranked(c, options, self.watch.remaining(self.state.deck.cards),
                                               [self.foresight.states(i) for i in range(len(c.enemies))], names, c.turn)
                    plan = options[0] if options is not before else plan  # the same list: nothing was compared
                    if plan.actions != now.actions:
                        self.say(f"  looking ahead: {describe(c, plan)}; {plan.ahead} [{time.time() - t1:.1f}s]")
                        self.log(kind="lookahead", turn=c.turn, plan=describe(c, plan), instead_of=describe(c, now),
                                 seconds=round(time.time() - t1, 2))
                nudge = bool(potions) and len(self.potion_nudges) < 2 and c.turn not in self.potion_nudges and (
                    c.turn != 2 or spend == "emergency")
                if nudge:
                    self.potion_nudges.add(c.turn)
                sure = ideas.on("trust") and simulator_sure(c, options, potions)
                if sure:
                    ch = simulator_choice(c, options[0], "clearly the best over the next turns")
                    llm.last.update(seconds=0.0, error="", tokens=0, wrote=0, first=0.0, load=0.0, asked=0, thought=0)
                else:
                    ch = decide_fight(c, options, names, self.relics_left(), plan, new_cards, self.fight_build_plan(),
                                      potions, spend, belt_slots(img, self.state.ascension), len(belt), nudge,
                                      self.state.notes.fight_lines(), room=self.fight_kind(c),
                                      build=committed_build(self.state.build, self.state.build_floor),
                                      tired=getattr(self, "tired", None) == (self.state.floor, c.turn))
                    if ch.ran_out:  # the rest of this turn, also after a potion, is asked without thinking
                        self.tired = (self.state.floor, c.turn)
                asked = {"asks": ch.tries} if len(ch.tries) > 1 else {}
                beside = {"sure": sure, **asked, **compared(c, options, ch)}
            if potions and ch.potion is None and rule.potion is not None and (
                    ch.source == "simulator"
                    or (spend == "emergency" and not any(isinstance(s, PotionStep) for s in ch.rest))):
                # No answer from the LLM, or it would die holding a potion that helps.
                ch = FightChoice(None, rule.why, "rules", [], PotionStep(rule.potion.name, rule.target))
            foes = q["foes"] if queued is not None else [(e.x, e.max_hp) for e in c.enemies]
            if ch.potion is not None:
                p = match_potion(ch.potion.name, potions)
                if queued is None:
                    self.log(kind="llm_potion", choice=ch.potion.name, source=ch.source, turn=c.turn, seconds=round(llm.last["seconds"], 2),
                             error=llm.last["error"], prompt_tokens=llm.last["tokens"], wrote=llm.last["wrote"],
                             first=round(llm.last["first"], 2), enemies=list(self.name_cache.values()), **beside)
                self.fight_queue = {"turn": c.turn, "expect": +hand_now, "rest": ch.rest, "potions": True, "foes": foes,
                                    "reason": ch.reason if queued is None else q["reason"]}
                self.live.potion_made(c, p, ch.potion.target, ch.reason, ch.source)
                if not self.use_potion(c, p, ch.potion.target, ch.reason, ch.source):
                    self.fight_queue = None
                return True
            first = ch.action
            if first is not None:
                after = hand_now.copy()
                after[c.hand[first.card].name.rstrip("+")] -= 1
                self.fight_queue = {"turn": c.turn, "expect": +after, "rest": ch.rest,
                                    "foes": foes, "potions": bool(potions) or (queued is not None and q["potions"]),
                                    "reason": ch.reason if queued is None else q["reason"]}
            else:
                self.fight_queue = None
            what = "end turn" if first is None else (c.hand[first.card].name + (
                f" -> enemy {first.target + 1}" if first.target is not None else ""))
            secs = "" if ch.source == "llm plan" else f" [{llm.last['seconds']:.1f}s]"
            self.say(f"  {ch.source}: {what} ({ch.reason}){secs}")
            self.log(kind="llm_fight", choice=what, reason=ch.reason, source=ch.source, enemies=list(self.name_cache.values()),
                     **({} if ch.source == "llm plan" else dict(  # no question was asked for the later cards of a plan
                         seconds=round(llm.last["seconds"], 2), error=llm.last["error"], thinking=llm.last["think"],
                         gave_up=llm.last["gave_up"], prompt_tokens=llm.last["tokens"], wrote=llm.last["wrote"],
                         first=round(llm.last["first"], 2), load=round(llm.last["load"], 2),
                         asked=llm.last["asked"], thought=llm.last["thought"], energy=c.energy,
                         rest=[x.name if isinstance(x, PotionStep) else x[0] for x in ch.rest], **beside)))
        self.live.card_made(c, first, *((ch.reason, ch.source) if self.use_llm else ()))
        self.lap("think", time.time() - t0)
        t0 = time.time()
        if first is not None:
            a = first
            card = c.hand[a.card]
            e = card.effects
            if changes_intents(c, e, a.target):
                self.intent_read = None  # it may debuff the enemies: read their numbers again
                self.slot_cache.clear()
            drops = c.enemies[a.target].drop_points if a.target is not None else [(0.5, 0.42), (0.5, 0.3)]
            if card.effects is not None and card.effects.condition:
                drops = drops[:1]  # "Can only be played if ...": one try; if it bounces the condition is not met
            for i, target in enumerate(drops):
                self.guard()
                inputs.drag(self.win, card.grab_point, target)
                self.remember_pointer()
                self.move(*REST)
                if self.card_was_played(c, self.intent_read is None or bool(e.damage)):
                    aim = "" if a.target is None else f" -> enemy {a.target + 1}"
                    self.live.played()
                    self.state.notes.played(c.turn, card.name + aim)
                    self.watch.played(c, a.card)
                    cost = c.energy if card.x_cost else card.cost
                    self.left = c.turn, None if cost is None else max(0, c.energy - cost) + (e.energy if e else 0), len(c.hand) - 1
                    self.watch.aimed(c, a.target, card.effects, card.x_cost)
                    self.expect_choice(card)
                    self.state.save()
                    break
                self.say(f"  {card.name} did not play (drop {i + 1} of {len(drops)} missed)")
            else:
                self.blocked.add((c.turn, card.name))
                self.say(f"  {card.name} would not play; leaving it out this turn")
                self.log(kind="play_failed", card=card.name, turn=c.turn)
                self.live.refused()
            self.lap("play", time.time() - t0)
            self.say("  time: " + ", ".join(f"{k} {v:.1f}s" for k, v in self.times.items()))
            self.log(kind="timing", **{k: round(v, 2) for k, v in self.times.items()}, split=self.split)
        else:
            self.end_turn(c)
        return True

    def turn_is_over(self, c: Combat) -> bool:
        """No card in hand can be played and no potion is worth a thought: the turn can end without reading the enemies'
        numbers again and without asking the LLM (that took 2 to 4 s, on nearly every turn). Only after a card was played
        this turn, so the enemies have been looked at; when anything is unclear the answer is no."""
        if not self.watch.cards or self.belt is None:
            return False
        q = self.fight_queue
        if self.belt:
            if not (q and q["turn"] == c.turn and not q["potions"]):
                return False  # with potions: only if there was no reason to use one when this turn was planned
            before = self.last_fight
            texts = [parse(k.get("text") or "") for h in c.hand if cx.available() and (k := cx.card(h.name))]
            hand_hurts = sum(t.end_hurt + t.end_loss for t in texts)  # Wither, Burn
            if before is None or before.turn != c.turn or c.hp <= NEAR_DEATH + hand_hurts + max(
                    0, sum(e.incoming for e in before.enemies if e.hp > 0) + before.gas - c.block):
                return False  # nor if the turn went worse than planned and one may be needed to live
        for card in c.hand:
            if (c.turn, card.name) in self.blocked or card.cost is not None and card.cost > c.energy:
                continue
            known = cx.card(card.name) if card.cost is None and cx.available() else None
            if not (known and parse(known.get("text") or "", str(known.get("type", "")).title()).unplayable):
                return False
        return True

    def fewer_than_left(self, c: Combat) -> bool:
        """Less energy or fewer cards were read than the last card should have left: a misread would end the turn with
        cards unplayed, and that cannot be taken back."""
        turn, energy, cards = self.left or (None, 0, 0)
        return turn != c.turn or energy is None or c.energy < energy or len(c.hand) < cards

    def expect_choice(self, card: Card) -> None:
        """Seeker Strike shows 3 cards to choose from, with a title that is not always read. The bot took it for its turn and
        clicked End Turn for two and a half hours (2026-12-29)."""
        self.end_clicks = (None, 0)
        known = cx.card(card.name) if cx.available() else None
        texts = (card.effects.text if card.effects else "", (known or {}).get("text") or "")
        if any(re.search(r"choose\s*(1|one)\s*of\s*\d+\s*(random\s*)?cards", t, re.I) for t in texts):
            self.choice_until = time.time() + 15

    def end_turn(self, c: Combat) -> None:
        turn, n = self.end_clicks
        self.end_clicks = (c.turn, n + 1 if turn == c.turn else 1)
        if self.end_clicks[1] > MOST_ENDS:
            self.end_clicks = (None, 0)
            raise Stuck(f"turn {c.turn} does not end")
        if self.end_clicks[1] >= 3:  # something lies over the fight, most likely cards to choose from
            self.choice_until = time.time() + 15
        self.guard()
        if self.end_clicks[1] == 2:  # the first click did nothing: a card may hang on the pointer, and its text be a wrong one
            inputs.click(self.win, *shopread.PARK, right=True)
            self.forget_texts()
            pause(0.4)
        inputs.click(self.win, *END_TURN)
        self.live.turn_ended(c)
        self.state.notes.turn_ended(c.turn)
        self.watch.end_turn(c)
        self.state.save()
        self.remember_pointer()
        self.move(*REST)
        self.turns_played += 1
        self.fight_queue = None
        self.intent_cache.clear()
        self.clear_intents.clear()
        self.intent_seen.clear()
        self.intent_read = None
        pause(1.0)

    # ---------- rewards
    def loot_step(self, lines, W, H, img=None) -> bool:
        """Loot screen: take each reward top to bottom (the card reward opens the card choice), then go on."""
        rows = [l for l in lines if 0.4 < l.center[0] / W < 0.62 and 0.33 < l.center[1] / H < 0.68
                and "loot" not in l.text.lower() and re.search(r"[A-Za-z]{3}", l.text)]
        rows.sort(key=lambda l: l.center[1])
        # A skipped card reward stays listed on the loot screen; opening it again would loop.
        todo = [r for r in rows if self.loot_clicks.get(r.text, 0) < (4 if re.search(r"card", r.text, re.I) else 2)
                and not (self.card_skipped and re.search(r"card", r.text, re.I))]
        self.say("loot: " + (", ".join(r.text for r in rows) or "nothing left"))
        if not self.play:
            return False
        self.guard()
        if todo:
            r = todo[0]
            if (img is not None and self.loot_clicks.get(r.text, 0) == 1 and r.text not in self.swaps
                    and "Sozu" not in self.relics  # no potion can be had with it: none is thrown away for one
                    and not re.search(r"\bcard\b|\bgold\b", r.text, re.I)
                    and ("potion" in r.text.lower() or not (cx.available() and cx.relic(r.text)))
                    and len(filled_slots(img, self.state.ascension)) >= belt_slots(img, self.state.ascension)):
                # It was clicked and is still there while the belt is full: a potion without room.
                self.swaps.add(r.text)
                freed = self.swap_potion(r, W, H)
                self.loot_clicks[r.text] = 0 if freed else 99
                self.move(*REST)
                pause(0.4)
                return True
            self.loot_clicks[r.text] = self.loot_clicks.get(r.text, 0) + 1
            self.live.did(f"clicked the reward {r.text}")
            inputs.click(self.win, r.center[0] / W, r.center[1] / H)
        else:
            if rows:
                self.say("  left behind" + (" (card skipped on purpose)" if self.card_skipped else " (could not take)")
                         + ": " + ", ".join(r.text for r in rows))
            inputs.click(self.win, *LOOT_PROCEED)
            self.loot_clicks.clear()
            self.swaps.clear()
        self.remember_pointer()
        self.move(*REST)
        pause(0.8)
        return True

    def pack_step(self, packs: list) -> None:
        """Scroll Boxes: "Choose a Pack" (run 25). Open the pack whose cards rate best together, then press the check mark.
        The cards come into the tracked deck at the next map, where the deck's size no longer fits (sync_deck)."""
        if packs:
            worth = []
            for x, y, names in packs:
                known = [k for n in names if cx.available() and (k := cx.card(offered_name(n)))]
                offers = [Offer(k["name"], int(k["cost"]) if str(k.get("cost")).isdigit() else None, (k.get("type") or "").capitalize(),
                                k.get("text") or "", x, y) for k in known]
                worth.append(round(sum(v for v, _ in choose(offers, self.state.deck, self.state.floor).values), 1))
            best = max(range(len(packs)), key=lambda i: worth[i])
            self.say("pack: " + "; ".join(f"{', '.join(p[2])} {w}" for p, w in zip(packs, worth)) + f" -> number {best + 1}")
            self.log(kind="pack", packs=[p[2] for p in packs], worth=worth, pick=best + 1)
        else:
            self.say("pack: opened; the check mark takes it")
        self.guard()
        inputs.click(self.win, *(packs[best][:2] if packs else CONFIRM))
        self.remember_pointer()
        self.move(*REST)
        pause(1.5)

    def card_choice_step(self, img, lines, W, H) -> bool:
        offers = read_card_choice(lines, W, H)
        if not offers:
            return False
        # Card text is small: read each card's text again at 2x so small numbers are not lost.
        for o in offers:
            o.name = offered_name(o.name)
            x0, x1 = int((o.x - 0.075) * W), int((o.x + 0.075) * W)
            y0, y1 = int((o.y + 0.15) * H), int((o.y + 0.3) * H)
            y0, y1 = int((o.y + 0.14) * H), int((o.y + 0.27) * H)
            body = [l for l in self.ocr.read(img[y0:y1, x0:x1], scale=2.0)
                    if l.text.strip().lower() not in ("attack", "skill", "power")
                    and not re.match(r"^\d+\s*/\s*\d*$", l.text.strip())]
            if body:
                o.text = join_text(body, H)
        can_skip = any(l.text.strip().lower() == "skip" for l in lines)
        if can_skip and too_thin(self.state.deck, self.state.floor):
            can_skip = False
            self.say(f"  only {len(self.state.deck.cards)} cards in act 1: one of these is taken")
        self.live.reward(img, offers, can_skip)
        ch = choose(offers, self.state.deck, self.state.floor, can_skip)
        if self.use_llm:
            st = self.state
            lc = decide_pick(offers, st.deck, st.floor, st.build, st.build_floor, can_skip, st.hp or 1,
                             st.max_hp or 1, ch.pick, self.relics_left(), st.notes.run_lines())
            commits = lc.build != "flexible" and st.floor >= 4 and not st.build_floor  # also a build named before floor 4
            if lc.build != st.build or commits:
                if lc.build != "flexible" and st.floor >= 4:
                    st.build_floor = st.floor  # committed (or a commitment with no pieces changed): it sticks
                self.say(f"  build: {st.build} -> {lc.build}" + (" (committed)" if st.build_floor else ""))
                st.build = lc.build
                st.save()
            ch.pick = lc.pick
            ch.why = f"{lc.source}: " + ("skip" if lc.pick is None else f"take {offers[lc.pick].name}") + f" ({lc.reason})"
            self.log(kind="llm_pick", pick=None if lc.pick is None else offers[lc.pick].name, build=st.build,
                     committed_at=st.build_floor, reason=lc.reason, source=lc.source)
        for o, (v, why) in zip(offers, ch.values):
            self.say(f"  {o.name} ({o.cost}) {v}: {o.text}" + (f"  [{'; '.join(why)}]" if why else ""))
        self.say("  " + ch.why)
        self.log(kind="card_choice", offers=[o.__dict__ for o in offers], values=[v for v, _ in ch.values],
                 bar=ch.bar, pick=None if ch.pick is None else offers[ch.pick].name, why=ch.why,
                 deck=len(self.state.deck.cards), floor=self.state.floor, play=self.play)
        if not self.play:
            return False
        again = button(lines, "reroll", W, H)
        if ch.pick is None and again and not self.rerolled:
            self.say("  none of these: rerolling the cards once")
            self.live.did("rerolled the offered cards")
            self.rerolled = True  # once per reward, also if the button stays
            self.guard()
            inputs.click(self.win, *again)
            self.remember_pointer()
            self.move(*REST)
            pause(1.5)
            return True
        self.rerolled = False
        self.live.reward_made(ch.pick, *((lc.reason, lc.source) if self.use_llm else ("", "rules")))
        self.guard()
        self.state.notes.pick(self.state.floor, None if ch.pick is None else offers[ch.pick].name,
                              [o.name for o in offers], lc.reason if self.use_llm and lc.source == "llm" else "")
        self.state.save()
        if ch.pick is None:
            inputs.click(self.win, *(button(lines, "skip", W, H) or CHOICE_SKIP))
            self.card_skipped = True  # the loot screen keeps the card row: do not open it again
        else:
            o = offers[ch.pick]
            inputs.click(self.win, o.x, o.y + 0.12)
            self.state.add(o.name, o.kind, usable_text(o.name, o.kind, o.text), o.cost)
        self.remember_pointer()
        self.move(*REST)
        pause(1.0)
        return True

    # ---------- map
    def map_step(self, img, lines, W, H) -> bool:
        m = read_map(img)
        s = self.state
        # A fresh map (nothing visited yet: the start of a run or of an act) gets a random picture first.
        if (self.play and self.draw and m.current is None and s.floor not in s.drawn_floors):
            pic = pick_picture(s.drawn_images)
            if pic is not None:
                self.say(f"map: a fresh map; drawing {pic.name}")
                n = draw_on_map(self.win, inputs, pic, guard=self.guard, after_stroke=self.remember_pointer)
                self.remember_pointer()
                s.drawn_images.append(pic.name)
                s.drawn_floors.append(s.floor)
                s.save()
                self.log(kind="drawing", picture=pic.name, strokes=n, floor=s.floor)
                self.say(f"  drew {n} strokes")
                self.move(*REST)
                return True
        if s.floor == 0 or not s.hp:
            return False
        if self.play:
            self.read_relics(img)
            self.read_boss(img)
        if self.play and self.mapping == "teammates":
            acted = self.follow_teammates(m)
            if acted is not None:
                return acted
        if self.play and m.current is None and any(r.reachable for r in m.rooms):
            # The resting mouse lies on the map, and the room under it is drawn dark, as if it could be entered: the
            # Ancient below was never visited (start of act 3, 2026-12-30). Look again without the mouse.
            self.move(*shopread.PARK)
            pause(0.4)
            img = self.frame()
            m = read_map(img)
        if self.play and not any(r.reachable for r in m.rooms):
            for _ in range(3):  # rooms that can be entered pulse, and one look can miss them
                pause(0.35)
                img = self.frame()
                m = read_map(img)
                if any(r.reachable for r in m.rooms):
                    break
            none = not any(r.reachable for r in m.rooms)
            # With no room above this one the boss is next, and it never reads as a room that can be entered: go for
            # it first (further down), and back to the room only if that click had no effect.
            boss_next = (m.current is not None and self.map_tries == 0
                         and not any(r.y < m.rooms[m.current].y - ROW_ABOVE for r in m.rooms))
            if (none and not boss_next
                    and any(l.text.strip().lower() == "proceed" and l.center[0] / W > 0.8 for l in lines)):
                # The room's own Proceed shows through: the map was opened before the room was finished (while
                # a campfire was still healing), so no room can be entered. Back to the room, and Proceed again.
                n = self.room_unfinished[1] + 1 if self.room_unfinished[0] == s.floor else 1
                self.room_unfinished = (s.floor, n)
                boss = boss_point(img) if n == 4 else None
                if boss is not None:  # before the run is given up for it: the boss may be next after all (run 23)
                    self.say("map: the room lets nobody out; trying the boss once")
                    self.log(kind="map", choice="boss, as a last try", play=self.play)
                    self.live.room(m.rooms, "boss", None, "No room can be entered, so the boss may be next.")
                    self.guard()
                    inputs.click(self.win, *boss)
                    self.remember_pointer()
                    self.move(*REST)
                    pause(1.5)
                    return True
                if n > 3:
                    raise Stuck("the map opens, but the game does not let the bot leave this room")
                self.say("map: the room is not finished yet; going back to it")
                self.log(kind="map", choice="back to the room", play=self.play)
                self.press(shopread.BACK, 2.5)
                return True
            low = max((r.y for r in m.rooms), default=0.45) + 0.06
            if none and m.current is None and low > 0.8 and (not s.route or s.route_pos >= len(s.route)):
                self.say("map: a new act, but the map is not at its bottom, where the Ancient stands; scrolling down")
                mapfull.to_bottom(self.win, inputs, lambda win: self.frame(), moved=self.remember_pointer)
                self.move(*shopread.PARK)
                pause(0.4)
                img = self.frame()
                m = read_map(img)
                none = not any(r.reachable for r in m.rooms)
                low = max((r.y for r in m.rooms), default=0.45) + 0.06
            ancient = None
            for _ in range(6 if none and m.current is None else 0):  # it pulses too, and at its largest it can be missed
                ancient = ancient_point(img, m.rooms)
                if ancient is not None:
                    break
                pause(0.3)
                img = self.frame()
            if none and m.current is None and ancient is None and low <= 0.8:  # rooms further down: the act has begun
                # Nothing is open and the bot is in no room: no route can start here. (Run 11 planned one 12 times.)
                self.no_start += 1
                self.say(f"map: no room is open and the act's first drawing was not found ({self.no_start})")
                if self.no_start == 1:
                    pause(1.0)
                    return False
                if self.no_start > 3:
                    self.no_start = 0
                    raise Stuck("no room on the map is open, and none reads as the current one")
                ancient = ANCIENT
            else:
                self.no_start = 0
            if ancient is not None:
                if self.map_tries >= 3:
                    raise Stuck("clicking the Ancient at the start of the act had no effect")
                self.say("map: a new act; visiting the Ancient at the bottom first")
                self.log(kind="map", choice="ancient", play=self.play)
                self.live.room(m.rooms, "ancient", None, "A new act begins with a visit to the Ancient.")
                self.last_room = "ancient"
                self.guard()
                inputs.click(self.win, *ancient)
                self.remember_pointer()
                self.move(*REST)
                self.map_tries += 1
                pause(1.5)
                return True
        if self.play and self.use_route:
            acted = self.route_step(m)
            if acted is not None:
                return acted
            img = self.frame()  # the route may have scrolled the map
            m = read_map(img)
        at_top = False
        if self.play and m.current is not None and not any(r.reachable for r in m.rooms):
            # Reachable rooms pulse in size; a look mid-pulse can miss one (a campfire was missed three
            # times and the boss was clicked instead). Look again a few times first.
            for _ in range(3):
                pause(0.35)
                img = self.frame()
                m2 = read_map(img)
                if any(r.reachable for r in m2.rooms):
                    m = m2
                    break
        if self.play and m.current is not None and not any(r.reachable for r in m.rooms):
            # Scroll up from here to the rooms that can be entered; reaching the top of the map without
            # finding one means the boss is next (the boss is not a legend icon).
            for k in range(mapfull.MAX_STEPS):
                before = self.frame()
                mapfull.scroll_by(self.win, inputs, 1, moved=self.remember_pointer)
                img = self.frame()
                if mapfull.same_view(before, img):
                    at_top = True
                    break
                m = read_map(img)
                if any(r.reachable for r in m.rooms):
                    self.say(f"  scrolled up {k + 1} step(s) to the rooms that can be entered")
                    break
            else:
                at_top = True
        info = RunInfo(s.hp, s.max_hp, s.gold, s.floor, s.ascension)
        ch = choose_room(m, info, s.deck)
        reach = [f"{m.rooms[i].kind}" for i, r in enumerate(m.rooms) if r.reachable]
        self.say(f"map: {len(m.rooms)} rooms, reachable {reach}; HP {s.hp}/{s.max_hp}, gold {s.gold}, "
                 f"floor {s.floor}, A{s.ascension}, deck {len(s.deck.cards)}; {deck_builds(s.deck.cards).describe()}")
        self.say("  route: " + ch.why)
        self.log(kind="map", reachable=reach, choice=None if ch.room is None else m.rooms[ch.room].kind,
                 why=ch.why, score=round(ch.score, 2), play=self.play)
        rooms_above = m.current is not None and any(r.y < m.rooms[m.current].y - ROW_ABOVE for r in m.rooms)
        if ch.room is None and self.play and rooms_above and not at_top:
            self.say("  rooms are drawn above but none reads as enterable; looking again")
            return False
        if ch.room is None and self.play:
            boss = boss_point(img)
            if boss is None and at_top:
                # The boss sits above the middle of the top row of rooms (measured: 0.264 of the window
                # above it); the boss finder by darkness misses the faded drawing of some bosses.
                tops = [r for r in find_rooms(img) if mapfull.VIEW_Y0 < r.y < mapfull.VIEW_Y1]
                if tops:
                    ty = min(r.y for r in tops)
                    if ty - mapfull.BOSS_ABOVE > 0.1:
                        boss = (mapfull.BOSS_X, ty - mapfull.BOSS_ABOVE)
            if boss is not None:
                self.say("  no normal room ahead: going to the boss")
                self.log(kind="map", choice="boss", play=self.play)
                self.live.room(m.rooms, "boss", None, "No room is left before the boss.")
                self.guard()
                inputs.click(self.win, *boss)
                self.remember_pointer()
                self.move(*REST)
                self.map_tries += 1
                pause(1.5)
                return True
        if not self.play or ch.room is None:
            return False
        if self.map_tries >= 3:
            self.say("  clicked the map 3 times without leaving it; stopping so you can look")
            raise Stuck("map click had no effect")
        r = m.rooms[ch.room]
        self.last_room = r.kind
        self.live.room(m.rooms, r, ch.why, f"The {r.kind} fits the deck and the HP best of the rooms ahead.")
        self.guard()
        inputs.click(self.win, r.x, r.y)
        self.remember_pointer()
        self.move(*REST)
        self.map_tries += 1
        pause(1.5)
        return True

    # ---------- the act's route (context/map_pathing_guide.md)
    def route_step(self, m) -> bool | None:
        """Plan the act's route from the whole map (fresh act, or a fork where things changed), draw it in
        red, and walk it. None when the route has nothing to say (finished: the boss is next)."""
        s = self.state
        # A fresh act: no visited room on screen, and either no route yet or the last one finished (a mid-act
        # screen scrolled away from the visited rooms must not count as a new act).
        fresh = m.current is None and (not s.route or s.route_pos >= len(s.route) or s.floor <= 1)
        if fresh and s.route:
            if s.floor - s.act_floor >= 10:  # once per act, also when a plan on the new map fails
                s.act += 1  # a fresh map after a finished route: the next act
                s.act_floor = s.floor
        if fresh and s.floor <= 2:
            s.act = 1
        here = s.route[s.route_pos - 1] if 0 < s.route_pos <= len(s.route) else None
        if fresh:
            s.act_fights = s.act_elites = 0
            s.route, s.route_pos, s.route_map = [], 0, []
            here = None
        entered = [r for r in s.route[:s.route_pos] if not r.get("anchor")]  # the anchor was counted before
        st = pp.State(s.act, s.hp, s.max_hp, s.gold, self.deck_strong(),
                      s.act_fights + sum(1 for r in entered if r["kind"] == "enemy"),
                      s.act_elites + sum(1 for r in entered if r["kind"] == "elite"))
        last = pp.State(s.act, s.route_hp, s.max_hp, s.route_gold, st.strong) if s.route else None
        why = ("a fresh act map" if fresh else "the plan did not match the map" if self.force_replan
               else "no plan for this act yet" if not s.route else None)
        if not why and self.mapping == "plan" and s.route_pos >= len(s.route) and self.rooms_left() > 3:
            why = "the last plan ended well before the boss"
        self.force_replan = False
        if not why and here is not None and s.route_pos < len(s.route) and self.mapping != "random":
            why = pp.should_replan(st, last, here["kind"], [r["kind"] for r in s.route[s.route_pos:]])  # a random route is kept for the whole act
        fm = None
        if why:
            fm = self.plan_route(st, here, why)
            if fm is None:
                return None
        if s.route_pos >= len(s.route):
            return None  # the route is done: the boss (handled by the normal map step)
        return self.walk_route(fm)

    def follow_teammates(self, m) -> bool | None:
        """Multiplayer: click the room a teammate votes for. A vote is spotted as a new colourful mark
        around a reachable room that was not there when the map opened. Waits up to TEAM_WAIT seconds;
        None (use the guide plan) if no vote shows. Screens are saved to shots/ to tune the detector."""
        reach = [r for r in m.rooms if r.reachable]
        if not reach:
            return None
        base = self.frame()
        t0 = time.time()
        self.say(f"map: waiting up to {TEAM_WAIT:.0f} s for a teammate's vote ({len(reach)} rooms to choose from)")
        while time.time() - t0 < TEAM_WAIT:
            pause(0.5)
            self.guard()
            img = self.frame()
            scores = [team_mark(base, img, r.x, r.y) for r in reach]
            k = max(range(len(reach)), key=lambda i: scores[i])
            if scores[k] >= TEAM_MIN:
                r = reach[k]
                self.save_shot(img, "teammates_vote")
                self.say(f"  a teammate voted for the {r.kind} (mark {scores[k]}); following")
                self.log(kind="map", choice=r.kind, why="teammate's vote", mark=scores[k], play=self.play)
                self.live.room(m.rooms, r, None, "A teammate voted for this room.")
                self.last_room = r.kind
                self.guard()
                inputs.click(self.win, r.x, r.y)
                self.remember_pointer()
                self.move(*REST)
                self.state.route, self.state.route_pos = [], 0  # the guide plan is re-made if it is needed later
                self.state.save()
                pause(1.5)
                return True
        self.save_shot(self.frame(), "teammates_none")
        self.say("  no teammate vote seen; planning by the guide instead")
        return None

    def save_shot(self, img, name):
        (ROOT / "shots").mkdir(exist_ok=True)
        cv2.imwrite(str(ROOT / "shots" / time.strftime(f"{name}_%Y%m%d_%H%M%S.png")), img)

    def read_boss(self, img) -> None:
        """Which boss this act ends with: its picture stands right of the floor number, and its tooltip names it. Looked
        up once per act (twice if the first look gives no name)."""
        s = self.state
        act = getattr(s, "act", 1)
        if s.notes.boss[0] == act or not cx.available() or not ideas.on("boss") or self.boss_looks.get(act, 0) >= 2:
            return
        self.boss_looks[act] = self.boss_looks.get(act, 0) + 1
        x = self.floor_x + BOSS_DX
        text = self.tooltip(x, 0.035, (x - 0.12, x + 0.3, 0.06, 0.3))
        self.move(*REST)
        name = boss_name(text, act)
        self.say(f"map: this act's boss is {name}" if name else f"map: the boss's name was not read ({text[:60]!r})")
        self.log(kind="boss", act=act, boss=name, text=text[:200])
        if name:
            s.notes.boss = [act, name]
            s.save()

    def read_relics(self, img) -> None:
        """The relic bar under the top bar: hover each icon and read its name (only when the number of
        icons changed, so about once per new relic)."""
        H, W = img.shape[:2]
        filled = []
        for k in range(RELIC_MAX):
            x = RELIC_X0 + k * RELIC_DX
            patch = img[int((RELIC_Y - 0.02) * H):int((RELIC_Y + 0.02) * H), int((x - 0.012) * W):int((x + 0.012) * W)]
            # Behind the relic bar the screen is dark; any icon (grey ones too) has bright pixels.
            filled.append((x, float((cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) > 80).mean()) >= 0.08))
            if len(filled) > 1 and not filled[-2][1] and not filled[-1][1]:
                break  # two empty places; a single dark one can be a used-up relic (Maw Bank)
        while filled and not filled[-1][1]:
            filled.pop()
        filled = [x for x, _ in filled]
        same = len(filled) == self.relic_slots
        if same and len(filled) <= self.relic_end:
            return
        # The map behind the bar can be bright, and then empty places count as filled. With as many as before, only the
        # place after the last relic can hold something new.
        start = self.relic_end if same else 0
        names, end, gap = list(self.relics) if same else [], start, 0
        for k in range(start, len(filled)):
            x = filled[k]
            text = " ".join(self.tooltip(x, RELIC_Y, (x - 0.01, x + 0.3, RELIC_Y + 0.015, RELIC_Y + 0.22)).split())
            text = re.sub(r"^[\d\W]+", "", text)  # the counter on the icon
            known = cx.relic_in(text)
            if not known and not looks_like_relic(text):
                gap += 1
                if same or gap == 2:
                    break  # the bar ended before this
                continue
            if not known:  # not in the list: the LLM gets its description as it was read
                self.say(f"  relic not recognized: {text[:160]}")
                self.log(kind="relic_unread", text=text[:300])
            if not (same and known and known["name"] in names):
                names.append(known["name"] if known else text[:200])
            end, gap = k + 1, 0
        self.relic_end = end
        if same and names == self.relics:
            self.move(*REST)
            return
        self.move(*REST)
        self.relics, self.relic_slots = names, len(filled)
        self.say(f"  relics: {', '.join(names) or 'none read'}")
        self.log(kind="relics", relics=names)

    def treasure_step(self, img) -> bool:
        """The open chest: hover each relic and read it, let the LLM pick the one that fits the build (a
        relic can decide the build while the deck is not committed), click it."""
        spots = find_relics(img)
        if not spots and self.chest_looks < 3:  # a grey relic does not stand out: point at where one would be
            self.chest_looks += 1
            x, y = CHEST_RELIC
            words = self.tooltip(x, y, (x - 0.03, x + 0.3, y - 0.05, y + 0.2)).split()
            if cx.relic_in(" ".join(words)):
                spots = [CHEST_RELIC]
            self.move(*REST)
        if not spots:
            return False  # taken already: the Proceed step goes on
        relics = []
        for x, y in spots:
            text = self.tooltip(x, y, (x - 0.03, x + 0.3, y - 0.05, y + 0.2))
            words = text.split()
            known = cx.relic_in(text)
            relics.append((known["name"] if known else " ".join(words[:2]), text))
        self.move(*REST)
        self.say("treasure: " + ", ".join(n for n, _ in relics))
        pick = self.pick_relic(relics, "chest", kind="treasure", step="relic")
        self.guard()
        inputs.click(self.win, *spots[pick])
        self.remember_pointer()
        self.move(*REST)
        self.last_room = ""
        pause(1.2)
        return True

    def pick_relic(self, relics: list[tuple[str, str]], place: str, **log) -> int:
        """Which of the relics (name, text) to take; a relic can decide the build."""
        st = self.state
        self.live.relic(relics, place, ("treasure_open", "unknown", "reward"))
        pick, reason, source = 0, "the only relic" if len(relics) == 1 else "the first relic", "rules"
        if self.use_llm:
            ch = decide_relic(relics, st.deck, st.floor, st.build, st.build_floor, st.hp or 1, st.max_hp or 1,
                              self.relics_left(), place, st.notes.run_lines())
            pick, reason, source = ch.pick, ch.reason, ch.source
            if ch.build != st.build:
                if ch.build != "flexible" and not st.build_floor:
                    st.build_floor = st.floor  # a relic that decides the build: it sticks for the run
                self.say(f"  build: {st.build} -> {ch.build}" + (" (committed)" if st.build_floor else ""))
                st.build = ch.build
                st.save()
        self.say(f"  {source}: take {relics[pick][0]} ({reason}) [{llm.last['seconds']:.1f}s]")
        self.log(**log, relics=[n for n, _ in relics], pick=relics[pick][0], reason=reason, source=source,
                 build=st.build)
        self.live.relic_made(relics[pick][0], reason if self.use_llm and len(relics) > 1 else None, source)
        if self.play:
            st.notes.choice(st.floor, f"took the relic {relics[pick][0]}")
            st.save()
        return pick

    def ancient_step(self, offers) -> None:
        """An Ancient (the start of acts 2 and 3) offers relics, laid out like Neow's options: the LLM picks one."""
        self.say("ancient: " + ", ".join(o.title for o in offers))
        # Several cards to choose on one grid: the bot can only choose one, so such a relic is a last resort.
        easy = [o for o in offers if not MANY_CARDS.search(o.text)] or offers
        for o in offers:
            if o not in easy:
                self.say(f"  {o.title}: left out, the bot cannot choose several cards at once yet")
        self.live.relic([(o.title, o.text) for o in offers], "gift from an Ancient", ("unknown", "reward"), whole=True)
        pick = self.pick_relic([(o.title, o.text) for o in easy], "gift from an Ancient", kind="ancient")
        if not self.play:
            return
        self.count_grid_try("ancient")
        self.guard()
        inputs.click(self.win, easy[pick].x, easy[pick].y)
        self.remember_pointer()
        self.move(*REST)
        pause(1.5)

    def deck_strong(self) -> bool:
        p = deck_power(self.state.deck, self.state.floor)
        return p.quality >= 0.8 or (p.aoe and p.scaling >= 1 and p.quality >= 0.4)

    def read_whole_map(self, from_bottom: bool = False):
        self.say("  reading the whole map; it scrolls for about 20 seconds (normal, not stuck)")
        if from_bottom:
            # A new act or run: the game may not open the map at the start, so go to the bottom first
            # (user's note, 2026-11-13). Mid-act reads start where the map already is.
            mapfull.to_bottom(self.win, inputs, grab, moved=self.remember_pointer)
        frames, offs = mapfull.capture(self.win, inputs, grab, moved=self.remember_pointer)
        self.remember_pointer()
        fm = mapfull.build(frames, offs)
        self.say(f"  whole map: {len(fm.rooms)} rooms in {len(fm.rows)} rows")
        return fm

    def rooms_left(self) -> int:
        """About how many rooms are left before the act's boss (seen: act 1's last campfire is floor 16; act 2 had
        14 rooms after the Ancient)."""
        s = self.state
        return max(0, (16 if s.act == 1 else s.act_floor + 14) - s.floor)

    def saved_map(self, why: str, here):
        """The map read at the start of the act, with the rooms on the open screen as they are now: a new plan then needs
        no scrolling. None: it has to be read (again)."""
        s = self.state
        if why in ("a fresh act map", "the last plan ended well before the boss"):
            return None  # nothing read yet, or not all of it
        if why == "the plan did not match the map" and not (self.room_closed or self.to_shop):
            return None  # the planned room was not where the map has it
        for look in range(3):  # a room can be missed while it pulses
            if look:
                pause(0.4)
            img = self.frame()
            off = mapfull.view_offset(img, [tuple(q[:3]) for q in s.route_map])
            fm = mapfull.from_saved(s.route_map, read_map(img).rooms, off)
            if fm is not None and (here is not None or any(r.visited for r in fm.rooms)):
                self.say(f"  planning from the map read before ({len(fm.rooms)} rooms in {len(fm.rows)} rows)")
                return fm
            if not s.route_map:
                break
        return None

    def plan_route(self, st, here, why, again: bool = False, read: bool = False):
        """Choose the way up from here. `again`: the second reading of the map; `read`: do not use the saved map."""
        s = self.state
        kept = {k: getattr(s, k) for k in ("route", "route_pos", "route_map", "act_fights", "act_elites")}
        came_from = here
        self.say(f"route: planning ({why}); act {st.act}, HP {st.hp}/{st.max_hp}, gold {st.gold}, "
                 f"deck {'strong' if st.strong else 'weak'}")
        fm = None if again or read else self.saved_map(why, here)
        saved = fm is not None
        if not saved:
            fm = self.read_whole_map(from_bottom=why == "a fresh act map")
        if not fm.rows:
            self.say("  no rooms read; using the step-by-step route")
            return None
        visited = [i for i, r in enumerate(fm.rooms) if r.visited]
        if visited:  # the room we stand on, as the map draws it (the topmost visited room)
            top = min(visited, key=lambda i: fm.rooms[i].y)
            here = {"kind": fm.rooms[top].kind, "x": fm.rooms[top].x, "y": fm.rooms[top].y, "anchor": True}
            # Each read has its own coordinates: the rooms already entered are kept as counts.
            s.act_fights, s.act_elites = st.fights_done, st.elites_done
            s.route, s.route_pos = [here], 1
        if here is None:
            starts = list(fm.rows[0])
        else:
            cur = min(range(len(fm.rooms)), key=lambda i: abs(fm.rooms[i].x - here["x"]) + abs(fm.rooms[i].y - here["y"]))
            starts = pp.first_rooms(fm.rows, cur, list(fm.rooms[cur].up),
                                    [i for i, r in enumerate(fm.rooms) if r.reachable], self.room_closed)
        nodes = [pp.Node(r.kind, next(k for k, row in enumerate(fm.rows) if i in row), r.x, list(r.up))
                 for i, r in enumerate(fm.rooms)]
        if self.mapping == "random":
            every = pp.routes_from(nodes, starts)
            routes = [pp.score(pp.facts(nodes, random.choice(every), st), st)] if every else []
        else:
            shop = pp.shop_first(nodes, starts, st) if self.to_shop else None
            if self.to_shop and shop is None:
                self.say("  no shop can be reached in this act any more; using the normal plan")
            routes = [shop] if shop else pp.top_routes(nodes, starts, st)
        if not routes:
            if saved:
                for k, v in kept.items():
                    setattr(s, k, v)
                self.say("  the map read before leads nowhere from here; reading it again")
                return self.plan_route(st, came_from, why, read=True)
            self.say("  no route found on the map; using the step-by-step route")
            return None
        # Every route goes up to the last row, below the boss. If none does, paths were missed on this read.
        # (One row less is fine: a stray icon can make a row too many.)
        # And a map read only in part has too few rows itself: the floor says how many rooms must be left.
        longest = max(len(r.nodes) for r in routes)
        if self.mapping == "plan" and (max(nodes[r.nodes[-1]].row for r in routes) < len(fm.rows) - 2
                                       or longest < self.rooms_left() - 3):
            if not saved:
                self.save_shot(self.frame(), "route_short")
            old_left = kept["route_pos"] < len(kept["route"])
            if not again or old_left:
                for k, v in kept.items():
                    setattr(s, k, v)
            if saved:
                self.say("  the map read before ends halfway up; reading it again")
                return self.plan_route(st, came_from, why, read=True)
            if not again:
                self.say("  the routes end halfway up the map: paths were missed; reading it once more")
                return self.plan_route(st, came_from, why, again=True)
            if old_left:
                self.say("  the routes still end halfway; keeping the old route")
                return None
        for k, r in enumerate(routes, 1):
            self.say(f"  {k}. [{r.score}] {r.summary()}".replace("\n", " "))
        self.live.route(routes, why)
        if self.mapping == "random":
            pick = pp.RoutePick(routes[0], "a random route (Mapping: random)", "random")
        elif self.to_shop and shop is not None:
            pick = pp.RoutePick(shop, f"the nearest shop, in {shop.shops[0] + 1} room(s), as asked", "rules")
        elif self.use_llm:
            pick = pp.pick_route(routes, st, deck_builds(s.deck.cards).describe(), s.notes.run_lines())
        else:
            pick = pp.RoutePick(routes[0], "highest score by the guide's rules", "rules")
        r = pick.route
        self.say(f"  {pick.source}: route {routes.index(r) + 1} ({pick.reason}) [{llm.last['seconds']:.1f}s]")
        self.log(kind="route", act=st.act, why=why, routes=[x.summary() for x in routes], pick=routes.index(r) + 1,
                 reason=pick.reason, source=pick.source)
        self.live.route_made(routes.index(r) + 1, pick.reason, pick.source)
        planned = [{"kind": fm.rooms[i].kind, "x": fm.rooms[i].x, "y": fm.rooms[i].y} for i in r.nodes]
        done = s.route[:s.route_pos] if here is not None else []
        s.route, s.route_pos = done + planned, len(done)
        s.route_map = mapfull.to_save(fm)
        s.route_hp, s.route_gold = s.hp, s.gold
        s.save()
        self.line_to = None  # the red line is drawn anew, on the way (draw_line)
        return fm

    def sync_route(self, here, off: float) -> None:
        """Set how far along the route the player is from the screen: the highest planned room drawn as
        visited. (Counting clicks went wrong when a click did not take.)"""
        s = self.state
        last = None
        for k, node in enumerate(s.route):
            sy = node["y"] + off
            if not (0.08 < sy < 0.97):
                continue
            near = [r for r in here.rooms if abs(r.x - node["x"]) < 0.025 and abs(r.y - sy) < 0.04]
            if near and near[0].visited:
                last = k
        if last is not None and last + 1 < s.route_pos and s.route[last + 1]["y"] + off < 0.12:
            return  # the screen ends above that room: the player is further up, not back there
        if last is not None and last + 1 != s.route_pos:
            self.say(f"  the map shows room {last + 1} of the route as the last one entered (was counting "
                     f"{s.route_pos}); following the map")
            s.route_pos = last + 1
            s.save()

    def draw_line(self, off: float) -> None:
        """Draw the route in red as far as this screen shows it. The rest follows as the map moves up with the player."""
        s = self.state
        at = max(0, s.route_pos - 1)  # the room the player stands on
        start = at if self.line_to is None else max(at, self.line_to)
        n = mapfull.draw_route(self.win, inputs, [(q["x"], q["y"]) for q in s.route[start:]], off, guard=self.guard,
                               after_stroke=self.remember_pointer, clear=self.line_to is None)
        self.line_to = start + n

    def walk_route(self, fm=None) -> bool | None:
        """Click the next planned room: scroll so it is on screen, check it is reachable there, click. None: the route
        does not lead on, and the room is chosen from the screen."""
        s = self.state
        known = [tuple(q[:3]) for q in s.route_map] or [(q["kind"], q["x"], q["y"]) for q in s.route]
        img = self.frame()
        off = mapfull.view_offset(img, known)
        for _ in range(2):  # rooms pulse, and the map may still be moving: look again before a long reading
            if off is not None:
                break
            pause(0.4)
            img = self.frame()
            off = mapfull.view_offset(img, known)
        if off is None:
            self.say("  cannot tell where the map is scrolled; planning again")
            self.force_replan = True
            return False
        here = read_map(img)
        for _ in range(4):  # from the current view: sync the position, then straight to the room if it is off screen
            self.sync_route(here, off)
            if s.route_pos >= len(s.route):
                return False
            nxt = s.route[s.route_pos]
            steps = mapfull.steps_to(nxt["y"] + off)
            if not steps:
                break
            mapfull.scroll_by(self.win, inputs, steps, moved=self.remember_pointer)
            img = self.frame()
            seen = mapfull.view_offset(img, known)
            off = seen if seen is not None else off + steps * mapfull.STEP
            here = read_map(img)
        nxt = s.route[s.route_pos]
        sy = nxt["y"] + off
        for look in range(10):  # rooms that can be entered pulse, and one look can miss the planned one
            near = [r for r in here.rooms if abs(r.x - nxt["x"]) < 0.025 and abs(r.y - sy) < 0.04]
            if near and (near[0].reachable or look >= 4):  # not read at all: it may be at its largest, so look longer
                break
            self.move(*shopread.PARK)  # the resting place lies on the map: a room under the mouse is drawn larger
            pause(0.4)
            here = read_map(self.frame())
        if not near or not near[0].reachable:
            self.save_shot(self.frame(), "route_unreachable")
            self.log(kind="route_unreachable", planned=nxt, offset=off,
                     rooms=[(r.kind, round(r.x, 3), round(r.y, 3), round(r.dark, 2), r.reachable) for r in here.rooms])
            self.say(f"  the planned {nxt['kind']} is not reachable on screen; planning again")
            self.room_closed = bool(near)
            self.route_failures += 1
            self.force_replan = self.route_failures < 2
            if not self.force_replan:
                self.say("  the route does not match the map twice; choosing the next room by itself")
                s.route_pos = len(s.route)
            s.save()
            return False if self.force_replan else None
        self.route_failures, self.room_closed = 0, False
        r = near[0]
        self.say(f"route: next {nxt['kind']} (room {s.route_pos + 1} of {len(s.route)})")
        if self.route_line:
            self.draw_line(off)
            pause(0.2)  # the pen is up before the click
        self.last_room = r.kind
        self.live.room(here.rooms, r)
        self.guard()
        inputs.click(self.win, r.x, r.y)
        self.remember_pointer()
        self.move(*REST)
        s.route_pos += 1
        s.save()
        self.map_tries += 1
        pause(1.5)
        return True

    # ---------- menus, new runs, Neow
    def click_line(self, lines, W, H, words) -> str | None:
        """Click the first line whose text is one of words (lower case). Returns what was clicked."""
        for w in words:
            for l in lines:
                if l.text.strip().lower() == w:
                    self.guard()
                    inputs.click(self.win, l.center[0] / W, l.center[1] / H)
                    self.remember_pointer()
                    self.move(*REST)
                    pause(1.2)
                    return l.text.strip()
        return None

    def menu_step(self, kind, img, lines, W, H) -> bool | None:
        """Main menu, mode, character and game-over screens. None if this is not such a screen."""
        if kind == "main_menu":
            if any(l.text.strip().lower() == "continue" for l in lines):
                self.say("main menu: continuing the saved run")
                self.solo.doubt(time.time())
                self.single = False
                self.click_line(lines, W, H, ["continue"])
                return True
            if self.max_runs is not None and self.runs_started >= self.max_runs:
                self.say(f"started {self.runs_started} run(s); stopping as asked")
                self.finished = True
                return False
            self.say("main menu: starting a new run")
            self.single = self.click_line(lines, W, H, ["singleplayer"]) is not None
            return True
        if kind == "mode_select":
            self.say("mode: Standard")
            self.click_line(lines, W, H, ["standard"])
            return True
        if kind == "char_select":
            if not any("ironclad" in l.text.lower() for l in lines):
                self.say("character: switching to the Ironclad (the only one the bot knows)")
                self.guard()
                inputs.click(self.win, *IRONCLAD_PORTRAIT)
                self.remember_pointer()
                pause(1.0)
                return True
            asc = next((l.text for l in lines if 0.33 < l.center[0] / W < 0.4 and 0.7 < l.center[1] / H < 0.8
                        and DIGITS.match(l.text.strip())), "?")
            if asc == "?" and any("no ascension" in l.text.lower() for l in lines):
                asc = "0"
            self.say(f"character: the Ironclad, ascension {asc} as selected in the game; embarking")
            self.guard()
            inputs.click(self.win, *CHAR_CONFIRM)
            self.remember_pointer()
            self.move(*REST)
            self.runs_started += 1
            if str(asc).isdigit():
                self.state.ascension = int(asc)
            self.live.unseen_end()
            self.review_unreviewed()
            self.live.new_run()
            self.state.new_run()  # a new deck from the start, not only when the floor number drops
            self.relic_slots, self.relic_end = -1, 0
            self.event_added = None
            self.forget_rooms()
            self.say(f"  new run: tracked deck reset to the starter deck ({len(self.state.deck.cards)} cards)")
            self.log(kind="new_run", ascension=asc, version=VERSION, off=sorted(ideas.off))
            if self.single and self.mapping != "teammates":
                self.solo.begin(time.time())
            else:  # someone else opened this screen: it may be a co-op lobby
                self.solo.end()
            self.single = False
            pause(2.5)
            return True
        if kind == "game_over":
            self.solo.end()
            text = " ".join(l.text for l in lines)
            self.say(f"game over screen: {text[:120]}")
            won = bool(re.search(r"\bvictory\b", text, re.I))
            if not self.state.reviewed and not self.state.review_tries:  # once per run, also when the bot is started again on this screen
                self.log(kind="game_over", floor=self.state.floor, hp=self.state.hp, deck=len(self.state.deck.cards),
                         won=won, version=VERSION, off=sorted(ideas.off))
                runlog.add(self.state, won)
                self.say(f"RUN {'WON' if won else 'LOST'} on floor {self.state.floor}, build {self.state.build}, {len(self.state.deck.cards)} cards")
            if self.use_llm and not self.state.reviewed:
                # The user's rule: after every run (death or win) the LLM learns from the log.
                self.learn(won)
            if self.click_line(lines, W, H, list(GAME_OVER_BUTTONS)) is None:
                self.guard()
                inputs.click(self.win, 0.5, 0.9)  # most game-over screens go on with a click
                self.remember_pointer()
                pause(1.5)
            return True
        return None

    def review_unreviewed(self, previous: bool = False):
        """The last run ended without its review (the game-over screen was not recognised, or the user
        clicked through it): review it now, before its deck and build are reset."""
        if not self.use_llm or self.state.reviewed or self.state.floor < 2:
            return
        self.say(f"review: the run that ended on floor {self.state.floor} was not reviewed yet; reviewing it now")
        self.learn(None, previous)

    def learn(self, won: bool | None, previous: bool = False):
        """The review of the run that ended. It counts as done when it has come to its end: one that was cut off (the bot was
        stopped for memory in its first seconds, 2026-12-29) is done again by the next bot, but only once."""
        s = self.state
        if s.review_tries < 2:
            s.review_tries, s.review_at = s.review_tries + 1, time.time()
            s.save()
            try:
                review_last_run([d.name for d in s.deck.cards], s.build, won, say=self.say, previous=previous, tell=self.live.lessons)
            except Exception as e:  # a failed review never stops the bot
                self.say(f"review failed: {e}")
        s.reviewed, s.review_at = True, 0.0
        s.save()
        self.live.lessons(None)  # does nothing if they have been written

    def neow_step(self, img, W, H) -> bool:
        """Neow's starting choice. Its text is white on bright blue: read once as it is (keeps the coloured
        keywords such as a red curse name) and once as black-on-white (keeps the spaces between words), and
        score each option on both readings together."""
        x0, x1, y0, y1 = NEOW_REGION
        crop = img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        white = cv2.cvtColor(255 - cv2.threshold(gray, 170, 255, cv2.THRESH_BINARY)[1], cv2.COLOR_GRAY2BGR)

        def options_of(picture):
            lines = [Line(l.text, (l.box[0] + int(x0 * W), l.box[1] + int(y0 * H), l.box[2], l.box[3]), l.confidence)
                     for l in self.ocr.read(picture, scale=2.0)]
            return read_options(lines, W, H, NEOW_REGION)

        opts, opts_white = options_of(crop), options_of(white)
        if len(opts_white) == len(opts):
            for o, w in zip(opts, opts_white):
                o.text = f"{w.text} | {o.text}"
        for o in opts:  # a curse can be misread ("ReceiveGreed", 2026-12-29: taken as if it were free gold)
            known = cx.relic(o.title, o.text) if cx.available() else None
            if known and known.get("text"):
                o.text += f" | {known['text']}"
        (ROOT / "shots").mkdir(exist_ok=True)
        cv2.imwrite(str(ROOT / "shots" / time.strftime("neow_%H%M%S.png")), img)
        if not opts:
            return False
        i, vals = best_option(opts, self.state.hp or 1, self.state.max_hp or 1, rules=learned_rules())
        for o, (v, why) in zip(opts, vals):
            self.say(f"  Neow: {o.title}: {o.text} => {v} {why}")
        self.say(f"  Neow: take {opts[i].title}")
        self.log(kind="neow", options=[f"{o.title}: {o.text}" for o in opts], values=[v for v, _ in vals],
                 pick=opts[i].title, play=self.play)
        if not self.play:
            return False
        self.live.relic([(o.title, o.text) for o in opts], "Neow", ("neow",), whole=True)
        self.live.relic_made(opts[i].title, None, "rules")
        self.live.offer_written = False
        self.track_event_card("Neow", opts[i])
        self.guard()
        inputs.click(self.win, opts[i].x, opts[i].y)
        self.remember_pointer()
        self.move(*REST)
        pause(1.5)
        return True

    def event_step(self, img, lines, W, H) -> bool | None:
        """An event: option boxes on the right. None if this screen has none."""
        low = "" if looks_like_event(lines, W, H) else low_event(lines, W, H)
        if not low and not looks_like_event(lines, W, H):
            return None
        region = LOW_EVENT if low else EVENT_REGION
        opts = read_options(lines, W, H, region)
        if not opts:
            return None
        title = next((l.text for l in sorted(lines, key=lambda l: l.center[1])
                      if 0.5 < l.center[0] / W < 0.9 and 0.15 < l.center[1] / H < 0.3), "event") if not low else (
            "An event without a title")
        story = low or self.event_story(img, title)
        if self.play and self.event_seen != (title, len(opts)):
            # The story types itself out letter by letter: read it again once it has had time to finish.
            self.event_seen = (title, len(opts))
            pause(1.5)
            img = self.frame()
            lines2, W, H = self.read(img)
            again = low_event(lines2, W, H) if low else self.event_story(img, title)
            if len(again) > len(story):
                story = again
            opts = read_options(lines2, W, H, region) or opts
            lines = lines2
        if all(option_hp_cost(o.text) for o in opts):
            # Every option hurts: the way out has only a title (Abyssal Baths; run 12 bathed until it died).
            opts = read_options(lines, W, H, region, bare=True) or opts
        self.live.event(title, story, opts)
        page = title, tuple((o.title, o.text) for o in opts)
        if self.event_clicks[0] != page:
            self.event_clicks = page, []
        dead = [t for t in self.event_clicks[1] if self.event_clicks[1].count(t) >= 2]
        if dead and any(o.title not in dead for o in opts):  # greyed out: "Broke" without gold (run 14)
            self.say(f"  event {title}: left out, clicking does nothing: " + ", ".join(sorted(set(dead))))
            opts = [o for o in opts if o.title not in dead]
        hp = self.state.hp or 1
        deadly = [o for o in opts if option_hp_cost(o.text) >= hp]
        if deadly:
            self.say(f"  event {title}: left out, it would kill: " + ", ".join(o.title for o in deadly))
            opts = [o for o in opts if o not in deadly]
            if not opts:
                raise Stuck(f"the only option read in {title} would kill the player")
        i, vals = best_option(opts, self.state.hp or 1, self.state.max_hp or 1, [d.name for d in self.state.deck.cards])
        for o, (v, why) in zip(opts, vals):
            self.say(f"  event {title}: {o.title}: {o.text} => {v} {why}")
        source, reason = "rules", ""
        if self.use_llm and len(opts) > 1:
            st = self.state
            ch = decide_event(title, story, [(o.title, o.text) for o in opts], st.deck, st.floor, st.build,
                              st.hp or 1, st.max_hp or 1, st.gold, i if i is not None else 0, st.notes.run_lines(),
                              committed_at=st.build_floor)
            i, source, reason = ch.option, ch.source, ch.reason
        if i is None:
            i = 0
        self.say(f"  event ({source}): take {opts[i].title}" + (f" ({reason}) [{llm.last['seconds']:.1f}s]" if reason else ""))
        self.log(kind="event", title=title, story=story[:300], options=[f"{o.title}: {o.text}" for o in opts],
                 values=[v for v, _ in vals], pick=opts[i].title, source=source, reason=reason, play=self.play)
        if not self.play:
            return False
        self.live.event_made(opts[i].title, reason, source, len(opts) == 1)
        self.event_clicks[1].append(opts[i].title)
        self.track_event_card(title, opts[i])
        self.state.notes.choice(self.state.floor, f"at {title} chose {opts[i].title}")
        self.state.save()
        self.guard()
        inputs.click(self.win, opts[i].x, opts[i].y)
        self.remember_pointer()
        self.move(*REST)
        pause(1.5)
        return True

    def track_event_card(self, title: str, option) -> None:
        """"Remove 2 Strikes. Add Ultimate Strike to your Deck.": the named card goes into the tracked deck, once
        also when the option has to be clicked again."""
        m = re.search(r"\bAdd\s+(?:an?\s+|(\d)\s+)?(?:additional\s+)?([A-Z][A-Za-z' !-]+?)\s+to\s+your\s+Deck", option.text) or (
            CURSE_GIVEN.search(option.text) or CARD_GIVEN.search(option.text))  # Sunken Treasury: "Gain 356 Gold. Receive Greed."
        what = (self.state.floor, title, option.title)
        if m and what != self.event_added:
            self.event_added = what
            names = [clean_name(m.group(2))]
            if " and " in names[0] and cx.card(names[0]) is None:  # Large Capsule: "Strike and Defend"
                names = [clean_name(n) for n in names[0].split(" and ")]
            for n in names * int(m.group(1) or 1):
                same = next((d for d in self.state.deck.cards if d.name == n), None)
                self.state.add(n, *((same.kind, same.text, same.cost) if same else ("Quest" if n in QUESTS else "", "", None)))
            self.state.save()
            self.say(f"  deck: added {m.group(2)}")
        gone = re.search(r"([A-Z][A-Za-z' !-]+?\+?)\s+is\s+removed\s+from\s+your\s+Deck", option.text)  # Slippery Bridge
        if gone and self.event_removed != (self.state.floor, title, option.text):
            self.event_removed = self.state.floor, title, option.text
            card = next((d for d in self.state.deck.cards if same_card(d.name, gone.group(1))), None)
            if card is not None:
                self.state.deck.cards.remove(card)
                self.state.save()
                self.say(f"  deck: {card.name} is gone")

    def event_story(self, img, title: str) -> str:
        """The event's story text, between its title and the option boxes (right half). It is faint grey on
        dark, so it is read again enlarged as dark text on white (plain reading garbled it)."""
        H, W = img.shape[:2]
        crop = img[int(0.2 * H):int(EVENT_REGION[2] * H), int(0.45 * W):int(0.95 * W)]
        g = cv2.normalize(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), None, 0, 255, cv2.NORM_MINMAX)
        ink = 255 - cv2.threshold(g, 90, 255, cv2.THRESH_BINARY)[1]
        lines = self.ocr.read(cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR), scale=2.0)
        lines = sorted(lines, key=lambda l: (l.box[1] // 20, l.box[0]))
        return " ".join(l.text for l in lines if l.text.strip() != title.strip() and l.text.strip() != "*").strip()

    # ---------- deck
    def read_grid_pages(self, max_pages: int = 6, min_name_y: float = 0.0) -> list:
        """Read the card grid on screen page by page, scrolling down until it stops moving."""
        pages, last = [], None
        for page in range(max_pages):
            if page:
                self.guard()
                inputs.move(self.win, 0.5, 0.6)
                inputs.wheel(self.win, -3)
                self.remember_pointer()
                self.move(*shopread.PARK)  # no tooltip over the names
                pause(0.6)
            img = self.frame()
            lines, W, H = self.read(img)
            cards = read_grid(lines, W, H, min_name_y)
            sig = page_names(cards)  # names only: OCR jitter in positions must not look like scrolling
            if sig == last:
                break
            pages.append(cards)
            last = sig
        return pages

    def count_deck(self, img) -> int | None:
        """The small number on the deck icon, read enlarged, on the map only. The look at the whole screen misses it there, so
        in all runs of December 2026 the tracked deck was never put right, up to 3 cards short. Two sizes have to agree."""
        floor, tries = self.counted
        if floor == self.state.floor and tries >= 2:
            return None
        self.counted = self.state.floor, tries + 1 if floor == self.state.floor else 1
        x0, x1, y0, y1 = DECK_COUNT
        reads = [[int(t) for t, fx, fy in self.crop_read(img, x0, x1, y0, y1, scale)
                  if re.fullmatch(r"\d{1,2}", t) and fx > 0.925 and fy > 0.035] for scale in DECK_COUNT_SCALES]
        if any(len(r) != 1 for r in reads) or len({r[0] for r in reads}) != 1 or reads[0][0] < 3:
            return None
        self.counted = self.state.floor, 2
        return reads[0][0]

    def sync_deck(self, screen_count: int) -> bool:
        """Open the deck view, read every card, and replace the tracked deck if the count matches."""
        key = screen_count - len(self.state.deck.cards)  # the same card is missing after every new one, too (run 4 of 2026-12-29: 9 looks)
        if self.unsynced.get(key, 0) >= 2:
            return False  # looked twice already: it would cost seconds on every floor
        self.unsynced = {**self.unsynced, key: self.unsynced.get(key, 0) + 1}
        self.say(f"deck: tracked {len(self.state.deck.cards)} cards, screen says {screen_count}; reading the deck view")
        for name in misread([c.name for c in self.state.deck.cards])[:max(0, len(self.state.deck.cards) - screen_count)]:
            self.state.deck.cards.remove(next(c for c in self.state.deck.cards if c.name == name))
            self.say(f"  deck: {name} was a misread name of a card already there; taken out")
        self.state.save()
        if len(self.state.deck.cards) == screen_count and not self.state.deck_stale:
            return True
        self.guard()
        inputs.click(self.win, *DECK_ICON)
        self.remember_pointer()
        pause(1.2)
        pages = self.read_grid_pages(max_pages=12, min_name_y=0.21)  # names below the sort bar
        known = {c.name for c in self.state.deck.cards}
        for c in [c for page in pages for c in page]:
            c.name = settle_name(c.name, known)
        cards = merge_pages(pages, screen_count)
        inputs.key(self.win, "esc")
        pause(0.8)
        self.move(*REST)
        names = [c.name for c in cards]
        if not cards:
            self.say("  deck view: no cards read (it may not have opened); will try once more")
            return None
        self.log(kind="deck_sync", read=names, pages=[[c.name for c in page] for page in pages], screen_count=screen_count, tracked=len(self.state.deck.cards))
        if len(cards) != screen_count:
            self.say(f"  deck view read {len(cards)} cards, not {screen_count}; tracked deck left as it was")
            return False
        if "Unknown card" in names:
            self.say("  deck view: a name was not read; tracked deck left as it was")
            return False
        from .draft import DeckCard
        old = {c.name: c for c in self.state.deck.cards}
        old_names = [c.name for c in self.state.deck.cards]
        self.state.deck.cards = [DeckCard(c.name, c.kind, c.text or (old[c.name].text if c.name in old else ""),
                                          old[c.name].cost if c.name in old else None) for c in cards]
        self.state.deck_stale = False
        self.state.save()
        self.unsynced = {}
        was = Counter(old_names)
        self.say(f"  deck synced: {', '.join(names)}; new: {', '.join((Counter(names) - was).elements()) or 'none'}; "
                 f"gone: {', '.join((was - Counter(names)).elements()) or 'none'}")
        return True

    # ---------- campfire
    def campfire_step(self, lines, W, H) -> bool:
        opts = campfire_options(lines, W, H)
        s = self.state
        self.live.campfire(opts, lines, W, H)
        rest = should_rest(s.hp, s.max_hp) or "smith" not in opts
        why = "under 75%: heal" if rest else "upgrade: HP is fine"
        self.smith_card = None
        cards = upgrade_order(s.deck, s.floor)
        if self.play and self.use_llm and ideas.on("campfire") and not rest and len(cards) > 1:
            ahead = [r["kind"].replace("merchant", "shop").replace("unknown", "event") for r in s.route[s.route_pos:]]
            self.smith_card, more = decide_upgrade(cards[:SMITH_FIRST], s.deck, s.floor, s.build, s.build_floor, s.hp,
                                                   s.max_hp, ahead + (["boss"] if s.route else []), s.notes.run_lines())
            why = f"{why}; card: {more}"
        pick = "rest" if rest and "rest" in opts else ("smith" if "smith" in opts else next(iter(opts), None))
        self.say(f"campfire: options {sorted(opts)}; HP {s.hp}/{s.max_hp} -> {pick}"
                 + (f" {self.smith_card}" if self.smith_card and pick == "smith" else "") + f" ({why})")
        self.log(kind="campfire", options=sorted(opts), pick=pick, hp=s.hp, max_hp=s.max_hp, play=self.play,
                 card=self.smith_card, why=why)
        if not self.play or pick is None:
            return False
        self.live.campfire_made(pick, s.hp, s.max_hp)
        self.guard()
        inputs.click(self.win, *opts[pick])
        self.remember_pointer()
        self.move(*REST)
        pause(4.0 if pick == "rest" else 1.5)  # Proceed during the healing opens a map with no way on
        return True

    def upgrade_step(self, img, lines, W, H) -> bool:
        """The deck grid: look at every page (scrolling), pick the best card, confirm with the check mark."""
        pages = []
        for page in range(4):
            if page:
                self.guard()
                inputs.move(self.win, 0.5, 0.6)
                inputs.wheel(self.win, -5)
                self.remember_pointer()
                self.move(*shopread.PARK)  # no tooltip over the names
                pause(0.7)
                img = self.frame()
                lines, W, H = self.read(img)
            cards = read_grid(lines, W, H)
            sig = [(c.name, round(c.y, 2)) for c in cards]
            if pages and sig == pages[-1][1]:
                break  # did not move: the end of the grid
            pages.append((cards, sig))
        known = {c.name for c in self.state.deck.cards}
        seen = {}
        for cards, _ in pages:
            for c in cards:
                c.name = settle_name(c.name, known)  # "+" read as "t", a letter misread, card text read as a name
                seen[c.name] = c
        for name, c in seen.items():
            if name == "Unknown card":
                continue
            if name not in known and name.rstrip("+") not in known:
                self.state.add(name, c.kind, c.text, None)  # a card the bot had not tracked (event, Neow, you)
                self.say(f"  deck: added {name}, seen on the grid but not tracked")
        self.live.upgrade(img, pages)
        best = None
        for cards, _ in pages:
            cards = [c for c in cards if c.name != "Unknown card"]
            i, scores = best_upgrade(cards, self.state.deck, self.state.floor)
            if i is not None and (best is None or scores[i][0] > best[0]):
                best = (scores[i][0], scores[i][1], cards[i])
        if best is None:
            self.say("  upgrade: nothing to upgrade")
            return False
        score, why, card = best
        if getattr(self, "smith_card", None):
            asked = next((c for cards, _ in pages for c in cards if c.name == self.smith_card), None)
            if asked is not None:
                card, why = asked, "chosen by Qwen4"
            self.smith_card = None
        self.say(f"  upgrade: {card.name} ({score:.1f}: {why})")
        self.log(kind="upgrade", card=card.name, score=round(score, 2), why=why, play=self.play)
        if not self.play:
            return False
        self.live.upgrade_made(card.name, "llm" if why == "chosen by Qwen4" else "rules")
        if not self.choose_on_grid(card.name, "upgrade"):
            return False
        self.guard()
        inputs.click(self.win, *CONFIRM)
        self.remember_pointer()
        self.move(*REST)
        for c in self.state.deck.cards:
            if c.name == card.name:
                c.name = card.name + "+"
                break
        self.state.save()
        pause(1.5)
        return True

    def forget_rooms(self) -> None:
        """A new run: what was counted by floor or act in the last one is over. A shop on floor 4 was passed by, because
        the run before had finished its own on floor 4 (2026-12-29, 343 gold left)."""
        self.shop_floor, self.shop_tries, self.shop_opens = -1, (-1, 0), 0
        self.room_unfinished, self.grid_tries, self.grid_pick = (-1, 0), (-1, "", 0), None
        self.unstick_before = (-1, [])
        self.boss_looks = {}
        self.counted, self.unsynced = (-1, 0), {}
        self.loot_clicks = {}
        self.card_skipped, self.event_seen, self.last_room = False, None, ""

    # ---------- shops
    def shop_step(self, kind, img, lines, W, H) -> None:
        """One shop visit: open the wares, decide, buy, close them. A purchase that opens a screen of its own
        (a relic that offers a card) ends the visit early; back at the wares it goes on with the gold left."""
        floor = self.state.floor
        if kind == "shop" and self.shop_floor == floor:
            self.press(shopread.BACK, 1.0)
            return
        tries = self.shop_tries[1] + 1 if self.shop_tries[0] == floor else 1
        self.shop_tries = (floor, tries)
        self.shop_opens = self.shop_opens + 1 if kind != "shop" else 0
        if tries > 6 or self.shop_opens > 3:  # each visit takes two tries: opening the wares and going through them
            self.shop_opens = 0
            self.say("shop: not getting anywhere here; leaving")
            self.shop_floor = floor
            return
        if kind != "shop":
            self.say("shop: opening the wares")
            self.press(shopread.MERCHANT, 1.2)
            return
        gone_through = self.buy_wares()
        self.live.shop_done()
        if gone_through:
            self.shop_floor = floor
            self.press(shopread.BACK, 1.0)

    def press(self, point, wait: float) -> None:
        """Click a point in the shop and park the mouse where it points at nothing."""
        self.guard()
        inputs.click(self.win, *point)
        self.remember_pointer()
        self.move(*shopread.PARK)
        pause(wait)

    def see_wares(self):
        """(wares, gold, picture) with the mouse parked; no wares when they are not on screen."""
        self.move(*shopread.PARK)
        pause(0.6)  # the merchant's hand stays a moment after a hover
        img = self.settled_frame()
        lines, W, H = self.read(img)
        wares = shopread.read_wares(lines, W, H) if shopread.wares_open(lines, W, H) else []
        return wares, read_top_bar(lines, W, H).gold, img

    def buy_wares(self) -> bool:
        """Read what is for sale, decide, and buy it in order. False if another screen came up on the way."""
        st = self.state
        wares, gold, img = self.see_wares()
        if not wares or gold is None:
            self.say("shop: the wares or the gold could not be read; looking again")
            return False
        st.gold = gold
        slots = belt_slots(img, st.ascension)
        run = sh.ShopRun(gold, st.deck, st.hp or 1, st.max_hp or 1, st.floor, st.build, st.build_floor,
                         self.relics_left(), len(filled_slots(img, st.ascension)), slots,
                         st.act >= 3 and bool(st.route) and not any(r["kind"] in ("merchant", "shop") for r in st.route[st.route_pos:]))
        offered = {"card": [], "relic": [], "potion": [], "removal": []}
        for w in wares:
            if w.kind in ("relic", "potion"):
                if w.price > gold or (w.kind == "potion" and not run.potion_room):
                    continue  # cannot be bought: not worth a hover
                w.name, w.text = self.ware_tooltip(w)
                known = cx.relic(w.name, w.text) if w.kind == "relic" and w.name else None
                w.name = known["name"] if known and not w.fake else w.name
            if w.name or w.kind == "removal":
                offered[w.kind].append(w)
            else:
                self.say(f"  {w.kind} {w.slot + 1} for {w.price}: name not read, left out")
        self.move(*shopread.PARK)
        shop = sh.Shop([sh.ShopCard(w.name, (cx.card(w.name) or {}).get("cost"), w.card_kind, w.text, w.price)
                        for w in offered["card"]],
                       [sh.ShopItem(w.name, w.text, w.price) for w in offered["relic"]],
                       [sh.ShopItem(w.name, w.text, w.price) for w in offered["potion"]],
                       offered["removal"][0].price if offered["removal"] else None)
        for c in shop.cards:
            c.cost = c.cost if isinstance(c.cost, int) else None  # X or unplayable
        self.say(f"shop: {gold} gold; " + ", ".join(f"{w.name or 'removal'} {w.price}" for ws in offered.values() for w in ws))
        self.live.shop(wares, gold, img)
        if wares[0].fake:
            self.say("  this is the Fake Merchant: at most two of his relics, if they are worth it")
            p = sh.plan_fakes(shop, run)
            buys, why = p.buys, f"rules: {p.why}"
        elif self.use_llm:
            ch = decide_shop(shop, run, st.notes.run_lines())
            buys, why = ch.buys, f"{ch.source}: {ch.reason}"
        else:
            p = sh.plan(shop, run)
            buys, why = p.buys, f"rules: {p.why}"
        self.say("  buy " + (", ".join(b.name + (f" ({b.target})" if b.target else "") for b in buys) or "nothing") + f" ({why})")
        self.log(kind="shop", floor=st.floor, gold=gold, offered=[w.__dict__ for ws in offered.values() for w in ws],
                 buys=[b.__dict__ for b in buys], why=why)
        self.live.shop_made(buys, why)
        for b in buys:
            want = offered[b.kind][b.index]
            for look in range(3):  # one look can misread a name, a price or the gold (Inflame, run 11)
                wares, gold, img = self.see_wares()
                if not wares:
                    return False  # another screen is up: the main loop deals with it, then comes back here
                now = next((w for w in wares if (w.kind, w.slot) == (want.kind, want.slot)), None)
                sure = (now is not None and gold is not None and now.price <= min(gold, want.price)
                        and (now.kind != "card" or now.name == want.name))
                if sure:
                    break
                read = "not there" if now is None else f"{now.name or now.kind} for {now.price}"
                self.say(f"  {b.name} for {want.price}: now read as {read}, with {gold} gold")
                pause(0.5)
            if not sure:
                self.say(f"  {b.name}: no longer as it was read; left")
                self.log(kind="shop_left", name=b.name, price=want.price, read=read, gold=gold)
                self.save_shot(img, "shop_left")
                continue
            if not self.buy(want, now.price, gold, b.target):
                self.save_shot(self.frame(), "shop_failed")
                self.say(f"  {b.name}: the gold did not go down; buying nothing more here")
                self.log(kind="shop_failed", name=b.name, price=now.price, gold=gold)
                break
        return True

    def ware_tooltip(self, w) -> tuple[str, str]:
        """(name, text) of a relic or potion for sale."""
        region = shopread.tooltip_region(w)
        x0, x1, y0, y1 = region
        for wait in (0.25, 0.6):
            self.move(w.x, w.y)
            img = self.hover_wait(region, timeout=1.0, min_wait=wait)
            H, W = img.shape[:2]
            crop = img[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
            found = self.ocr.read(crop)
            name, text = shopread.read_tooltip(found, H)
            if w.fake:
                name = shopread.fake_name(found)
                text = shopread.FAKES.get(name, "")
            if name and text:
                return name, text
            self.move(*shopread.PARK)
        return "", ""

    def gold_after(self, gold: int, price: int) -> int | None:
        """The gold once the price has been paid; None if it has not gone down after a few looks."""
        seen = None
        for _ in range(4):
            pause(0.5)
            lines, W, H = self.read(self.frame())
            now = read_top_bar(lines, W, H).gold
            if now == gold - price:
                return now
            if now is not None and now < gold and now == seen:  # another amount, but it holds still
                return now
            seen = now
        return None

    def buy(self, w, price: int, gold: int, target: str) -> bool:
        """Buy one thing and check that the gold went down. Then the run's own records follow."""
        st = self.state
        if w.kind == "removal":
            deck = list(st.deck.cards)
            self.press((w.x, w.y), 1.2)
            lines, W, H = self.read(self.settled_frame())
            opened = screen_kind(lines, W, H) == "remove_select"
            left = self.gold_after(gold, price) if opened and self.remove_step(target) else None
            if left is None:
                st.deck.cards = deck
                for _ in range(2):  # out of the card's preview, then out of the list
                    lines, W, H = self.read(self.settled_frame())
                    if screen_kind(lines, W, H) == "remove_select":
                        self.press(shopread.BACK, 1.0)
        else:
            self.press((w.x, w.y), 0.3)
            left = self.gold_after(gold, price)
            if left is not None and w.kind == "card":
                st.add(w.name, w.card_kind, w.text, (cx.card(w.name) or {}).get("cost"))
            elif left is not None and w.kind == "relic":
                self.relics.append(w.name)
                self.relic_end += 1  # its place in the bar is known: not read again as one more (run 16)
        if left is not None:
            st.gold = left
            self.say(f"  bought {w.name or 'the removal of ' + target} for {gold - left}; {left} gold left")
            self.log(kind="bought", ware=w.kind, name=w.name or target, paid=gold - left, gold=left)
            self.live.bought(w.name or f"the removal of {target}", gold - left, left)
            st.notes.choice(st.floor, "bought " + (w.name or f"the removal of {target}"))
        st.save()
        return left is not None

    def remove_step(self, want: str | None = None) -> bool:
        """"Choose a card to Remove.": look at every page, cut the worst card, confirm with the check mark.
        want: the card a shop decision chose; then only that one, checked on the preview before confirming."""
        pages = self.read_grid_pages()
        if want:
            for cards in pages:
                cards[:] = [c for c in cards if clean_name(c.name) == want]
        best = None
        for cards in pages:
            cards = [c for c in cards if clean_name(c.name) != "Unknown card"]
            i, scores = best_removal(cards, self.state.deck, self.state.floor)
            if i is not None and (best is None or scores[i][0] > best[0]):
                best = (scores[i][0], scores[i][1], cards[i])
        if best is None:
            self.say("  remove: no card found on the grid")
            return False
        score, why, card = best
        self.say(f"  remove: {card.name} ({why})")
        self.log(kind="remove", card=card.name, why=why, play=self.play)
        if not self.play:
            return False
        if not self.choose_on_grid(card.name, "remove"):
            return False
        self.guard()
        inputs.click(self.win, *CONFIRM)
        self.remember_pointer()
        self.move(*REST)
        for c in self.state.deck.cards:
            if c.name == card.name or c.name.rstrip("+") == card.name.rstrip("+"):
                self.state.deck.cards.remove(c)
                break
        self.state.save()
        pause(1.5)
        return True

    def any_number_step(self, img, lines, W, H) -> None:
        """"Choose any number of cards to replace." (Gambler's Brew): curses, statuses and Strikes go, then the check mark.
        To exhaust (Ashwater): only curses and statuses."""
        if self.prompt_tries >= 4:
            self.prompt_tries = 0
            raise Stuck("the choice of any number of cards did not go away")
        if self.prompt_tries == 0:
            self.save_shot(img, "any_number")  # to check the layout
            c = read_combat(lines, W, H)
            exhaust = any(re.search(r"\bto\s*exhaust\b", l.text, re.I) for l in lines or [])
            out = [h for h in (c.hand if c else []) if h.name == "Strike" and not exhaust or h.name.startswith("Wither")
                   or str((cx.card(h.name) or {}).get("type", "")).lower() in ("curse", "status")]
            self.say(f"  hand prompt: {'exhausting' if exhaust else 'replacing'} {', '.join(h.name for h in out) or 'what is chosen already'}")
            self.log(kind="hand_prompt", action="exhaust" if exhaust else "replace", picks=[h.name for h in out], play=self.play)
            for h in sorted(out, key=lambda h: -h.x)[:1]:  # one at a time: the hand moves together after each
                self.guard()
                inputs.click(self.win, h.x, h.y + 0.06)
                self.remember_pointer()
                self.move(*REST)
                pause(0.7)
                left = read_combat(*self.read(self.frame()))
                if len(out) > 1 and left is not None and len(left.hand) < len(c.hand):
                    return  # the next look takes the next one
        self.prompt_tries += 1
        self.guard()
        inputs.click(self.win, *CONFIRM)
        self.remember_pointer()
        self.move(*REST)
        pause(1.2)

    def hand_prompt_step(self, img, lines, W, H, prompt) -> bool:
        """A card asked to choose cards from the hand (upgrade, discard, exhaust): pick by the rules, confirm."""
        # "Confirm Card to Upgrade" with the card chosen: only the check mark is left. The same words can stand there with none
        # chosen, and no check mark (Armaments, run 25, stuck for 20 minutes): if it had no effect, a card is chosen.
        if prompt.confirm and self.prompt_tries % 2 == 0:
            self.say(f"  hand prompt: confirming the {prompt.action}")
            if not self.play:
                return False
            if self.prompt_tries >= 4:
                raise Stuck(f"the '{prompt.action}' confirm screen did not go away")
            self.prompt_tries += 1
            self.guard()
            inputs.click(self.win, *CONFIRM)
            self.remember_pointer()
            self.move(*REST)
            pause(1.0)
            return True
        c = read_combat(lines, W, H)
        hand = c.hand if c else []
        saved = {d.name: (d.kind, d.text) for d in self.state.deck.cards}
        for card in hand:
            kind, text = saved.get(card.name, ("", ""))
            card.effects = effects_for(card.name, text, kind, saved)
        energy = c.energy if c else 0
        if not hand:
            self.say(f"  hand prompt ({prompt.action}): no cards read in hand")
            return False
        if prompt.action == "upgrade":
            i, why = upgrade_pick(hand, self.pending_play)
            picks = [(i, why)] if i is not None else []
        else:
            choose_from = {"put": top_pick, "free": free_pick}.get(prompt.action, discard_pick)
            picks = choose_from(hand, self.pending_play, energy, prompt.count)
        self.say(f"  hand prompt: {prompt.action} {prompt.count}: "
                 + ", ".join(f"{hand[i].name} ({why})" for i, why in picks))
        self.log(kind="hand_prompt", action=prompt.action, picks=[hand[i].name for i, _ in picks], play=self.play)
        if not self.play or not picks:
            return False
        if self.prompt_tries >= (4 if prompt.confirm else 2):
            raise Stuck(f"the '{prompt.action}' prompt did not go away after choosing")
        self.prompt_tries += 1
        if prompt.action == "exhaust" and self.prompt_tries == 1:
            self.watch.gone += [hand[i].name for i, _ in picks]
        (ROOT / "shots").mkdir(exist_ok=True)
        cv2.imwrite(str(ROOT / "shots" / time.strftime("hand_prompt_%H%M%S.png")), img)  # to check the layout
        for i, _ in picks:
            self.guard()
            inputs.click(self.win, hand[i].x, hand[i].y + 0.06)
            self.remember_pointer()
            pause(0.5)
        pause(0.4)
        img2 = self.frame()
        lines2, W2, H2 = self.read(img2)
        cv2.imwrite(str(ROOT / "shots" / time.strftime("hand_prompt_chosen_%H%M%S.png")), img2)
        btn = next((l for l in lines2 if l.text.strip().lower() in ("confirm", "done", "ok")), None)
        self.guard()
        if btn is not None:
            inputs.click(self.win, btn.center[0] / W2, btn.center[1] / H2)
        elif read_prompt(" ".join(l.text for l in lines2)):
            inputs.click(self.win, *CONFIRM)  # the check mark, as on the other choose-a-card screens
        self.remember_pointer()
        self.move(*REST)
        pause(1.0)
        return True

    # ---------- main loop
    def run(self):
        self.win = find_game()
        if self.win is None:
            sys.exit("Slay the Spire 2 is not running.")
        self.say(f"found {self.win.title!r} {self.win.width}x{self.win.height}; mode: {'PLAY' if self.play else 'advise'}")
        set_state("playing" if self.play else "advising")
        doing.clear_note()  # "installing a fix" is over
        if self.use_llm:
            llm.tell = self.say
            # Load the model now, in the background, at the size the bot uses: the 35B takes 15 to 30 s to load
            # and would otherwise hold up the first decision.
            if trouble := llm.problem():
                self.say(trouble)
            threading.Thread(target=llm.warm_up, daemon=True).start()
        if self.play:
            bring_to_front(self.win)
            pause(0.3)
            self.win = find_settled() or self.win
            try:
                self.move(*REST)
            except (UserTookOver, inputs.NotInFront) as e:  # started while another window was in front
                self.wait_until_free(str(e))
        self.last_summary = None
        self.idle_since = time.time()
        try:
            while True:
                try:
                    if self.step():
                        if self.finished:
                            return
                        self.live.stuck(self.last_stop or "a screen the bot cannot handle")
                        if self.try_unstick("the bot was about to stop: " + (self.last_stop or "a screen it cannot handle")):
                            continue
                        return
                except Stuck as e:
                    self.live.stuck(str(e))
                    if self.try_unstick(f"the bot was about to stop: {e}"):
                        continue
                    raise
                except (UserTookOver, inputs.NotInFront) as e:
                    if not (self.play and self.resume):
                        raise
                    self.wait_until_free(str(e))
                    self.idle_since = time.time()
        except (Stuck, UserTookOver, inputs.NotInFront) as e:
            set_state("stopped", str(e))
            self.say(f"stopped: {e}")
            self.stuck_ding(f"stopped: {e}")
            self.log_unstuck_result("the bot stopped")
        except KeyboardInterrupt:
            set_state("stopped", "Ctrl+C")
            self.say("stopped (Ctrl+C)")

    def step(self) -> bool:
        """One look at the screen and at most one action. Returns True when the bot should stop."""
        if self.max_turns is not None and self.turns_played >= self.max_turns:
            self.say(f"played {self.turns_played} turn(s); stopping as asked")
            self.finished = True
            return True
        if self.play:
            self.guard()
        t0 = time.time()
        self.split, self.lap_from = {}, (self.ocr.spent, self.ocr.reads, waits.waited)
        if self.reuse is not None and time.time() - self.reuse[0] < 1.0:
            _, img, lines, W, H = self.reuse  # read just now, right after the card play
        else:
            img = self.settled_frame()
            lines, W, H = self.read(img)
        self.reuse = None
        self.times = {}
        self.lap("read", time.time() - t0)
        # The wares first: the cards for sale carry words that mean other screens.
        kind = "shop" if shopread.wares_open(lines, W, H) else screen_kind(lines, W, H)
        self.watch_progress(lines, H, kind)
        if kind == "paused":
            if kind != self.last_summary:
                self.say("the game is paused; press Resume and the bot carries on")
                self.last_summary = kind
            self.live.look(kind, None, lines, H)
            self.idle_since = time.time()
            pause(1.0)
            return False
        bar = read_top_bar(lines, W, H)
        if kind == "game_over" and bar.hp == 0 and any(re.search(r"\bvictory\b", l.text, re.I) for l in lines):
            bar.hp = None  # the end of a won run shows 0 HP too, after the Architect
        if bar.floor is None:  # the floor number is small: read it again larger
            # From just right of the stairs icon, which reads as a 1 (floor 5 came out as 15).
            got = [int(t) for t, fx, fy in self.crop_read(img, self.floor_x - 0.012, self.floor_x + 0.028, 0.0, 0.065, 2.0)
                   if DIGITS.match(t)]
            bar.floor = got[0] if got and got[0] >= self.state.floor else None  # a new run needs the clear read
        else:
            self.floor_x = bar.floor_x
        note = self.state.see(bar)  # it also takes misread floors out of the bar
        if note and note.startswith("new run"):
            self.forget_rooms()
            self.live.new_run()
        self.live.look(kind, bar, lines, H)
        if self.play and kind not in ("main_menu", "mode_select", "char_select", "game_over"):
            if why := self.solo.look(bar, time.time()):
                self.say("  " + why)
                self.log(kind="solo_lost", why=why)
        pile = next((l.text for l in lines if l.center[1] / H > 0.9
                     and re.search(r"choose\s*(a|\d+)\s*cards?\s*to\s*(put|add|return|place)", l.text, re.I)), None)
        if pile and kind in ("combat", "unknown", "enemy_turn"):
            self.live.choice_open()
            if self.pile_pick_step(img, lines, W, H, pile):
                self.idle_since = time.time()
            return False
        if self.play and kind in ("combat", "unknown", "enemy_turn") and any(ANY_NUMBER.search(l.text) for l in lines):
            self.live.choice_open()
            self.any_number_step(img, lines, W, H)
            self.idle_since = time.time()
            return False
        # Before the hand prompts: the offered cards' texts can carry their words ("Choose a Card ... Exhaust").
        choice = (self.fight_choice_lines(lines, W, H) if self.play and self.fighting
                  and kind in ("combat", "enemy_turn", "unknown", "card_choice") else None)
        if choice is not None:
            self.live.choice_open()
            self.fight_card_step(img, choice, W, H)
            self.idle_since = time.time()
            return False
        self.choice_tries = 0
        prompt = read_prompt(" ".join(l.text for l in lines if 0.08 < l.center[1] / H < 0.8))
        if prompt is not None and kind in ("combat", "unknown", "enemy_turn"):
            self.live.choice_open()
            if self.hand_prompt_step(img, lines, W, H, prompt):
                self.idle_since = time.time()
            return False
        if kind not in ("combat", "enemy_turn", "unknown") and self.name_cache and self.play and self.use_llm:
            threading.Thread(target=self.free_memory, daemon=True).start()  # a fight just ended
        self.prompt_tries = 0
        if kind != "map":
            self.map_tries = 0
        if kind != "treasure_open":
            self.chest_looks = 0
        if kind not in ("combat", "enemy_turn", "unknown"):
            told = self.state.notes.end_fight(self.state.hp)
            if told:
                self.state.save()
                self.say("notes: " + told)
                self.log(kind="notes", fight=told, run=self.state.notes.run_lines())
            self.name_cache.clear()  # out of the fight: the next fight's enemies are read fresh
            self.fighting, self.belt = False, None  # and so is the belt
            self.intent_cache.clear()  # keyed by turn: the last fight's must not answer for this one
            self.clear_intents.clear()
            self.intent_seen.clear()
            self.strips.clear()
            self.shell_seen = None
            self.minus.clear()
            self.eruption = giant.Eruption()
            self.watch = TurnWatch()
            self.end_clicks = (None, 0)
            self.foresight = Foresight(cx.monster)
            self.intent_places.clear()
            self.doubts_checked.clear()
            self.statuses.unknown.clear()
            self.told_powers.clear()
            self.slot_cache.clear()
            self.forget_texts()
        if note and note != self.last_note:
            self.say("note: " + note)
            self.log(kind="note", note=note)
            self.last_note = note
        if kind in ("main_menu", "mode_select", "char_select", "game_over"):
            if not self.play:
                if kind != self.last_summary:
                    self.say(f"screen: {kind}")
                    self.last_summary = kind
                pause(0.6)
                return False
            acted = self.menu_step(kind, img, lines, W, H)
            if acted is False:
                return True
            self.idle_since = time.time()
            return False
        if kind == "treasure_open" and self.play:
            if self.treasure_step(img):
                self.idle_since = time.time()
            return False
        in_treasure = self.last_room == "treasure" or (
            0 < self.state.route_pos <= len(self.state.route)
            and self.state.route[self.state.route_pos - 1]["kind"] == "treasure")
        if (kind == "unknown" and self.play and (in_treasure or closed_chest(img, self.last_room == "unknown"))
                and not any(0.2 < l.center[1] / H < 0.8 and 0.2 < l.center[0] / W < 0.8 for l in lines)):
            self.say("treasure: opening the chest")
            self.log(kind="treasure", step="open")
            self.guard()
            inputs.click(self.win, 0.52, 0.58)  # the closed chest in the middle of the room
            self.remember_pointer()
            self.move(*REST)
            pause(1.5)
            return False
        many = many_prompt(lines, H) if self.play and kind not in ("combat", "enemy_turn") else None
        if many is not None:
            if self.many_select_step(lines, W, H, *many):
                self.idle_since = time.time()
            return False
        if kind == "remove_select":
            if self.play or kind != self.last_summary:
                self.last_summary = kind
                if self.remove_step():
                    self.idle_since = time.time()
            pause(0.5)
            return False
        if kind in ("campfire", "upgrade_select"):
            sig = kind + "|" + str(self.state.floor)
            if self.play or sig != self.last_summary:
                self.last_summary = sig
                step = self.campfire_step(lines, W, H) if kind == "campfire" else self.upgrade_step(img, lines, W, H)
                if step:
                    self.idle_since = time.time()
            pause(0.5)
            return False
        offers = ancient_offers(lines, W, H) if kind in ("unknown", "reward") else []  # Pael's Wing: "card rewards"
        if offers:
            sig = "ancient|" + str(self.state.floor)
            if self.play or sig != self.last_summary:
                self.last_summary = sig
                self.ancient_step(offers)
                self.idle_since = time.time()
            pause(0.5)
            return False
        if self.play and kind in ("unknown", "reward", "neow") and not self.fighting and (
                (packs := read_packs(lines, W, H)) or pack_opened(lines, W, H)):
            self.pack_step(packs)
            self.idle_since = time.time()
            return False
        if kind == "neow":
            sig = "neow|" + str(self.state.floor)
            if self.play or sig != self.last_summary:
                self.last_summary = sig
                if self.neow_step(img, W, H):
                    self.idle_since = time.time()
            pause(0.5)
            return False
        select = next((l.text for l in lines if l.center[1] / H > 0.9 and re.search(
            r"(?:choose|select)\s*(a|\d+)\s*cards?\s*to\s*(enchant|transform|duplicate|copy|imbue|enhance)", l.text, re.I)), None)
        if select and kind not in ("combat", "enemy_turn"):
            if self.deck_select_step(img, lines, W, H, select):
                self.idle_since = time.time()
            return False
        if kind in ("loot", "card_choice"):
            lines = without_campfire(lines)
            # OCR of the same screen varies a little between frames; compare what matters only.
            if kind == "card_choice":
                sig = kind + "|" + "|".join(o.name for o in read_card_choice(lines, W, H))
            else:
                sig = kind + "|" + "|".join(sorted(l.text for l in lines if 0.33 < l.center[1] / H < 0.68
                                                   and 0.4 < l.center[0] / W < 0.62))
            if self.play or sig != self.last_summary:
                self.last_summary = sig
                step = self.loot_step(lines, W, H, img) if kind == "loot" else self.card_choice_step(img, lines, W, H)
                if step:
                    self.idle_since = time.time()
            pause(0.4)
            return False
        # Off the reward screens: the next loot screen starts with fresh click counts. (They were only
        # cleared on Proceed; after a card pick the screen can close by itself, so counts piled up over
        # fights until "Add a card to your deck" was left behind as "could not take".)
        if kind not in ("unknown",):
            self.loot_clicks.clear()
            self.swaps.clear()
            self.card_skipped = False
        if kind == "combat":
            if self.play:
                self.combat_step(img, lines, W, H)
                self.idle_since = time.time()
            else:
                c = read_combat(lines, W, H)
                s = c.summary() if c else None
                if s and s != self.last_summary:
                    self.last_summary = s
                    self.combat_step(img, lines, W, H)
                pause(0.5)
            return False
        if kind == "map" and self.play and bar.deck_count is None:
            bar.deck_count = self.count_deck(img)
            self.live.deck(bar.deck_count)
        if (kind == "map" and self.play and bar.deck_count is not None
                and (bar.deck_count != len(self.state.deck.cards) or self.state.deck_stale) and self.synced_floor != self.state.floor):
            ok = self.sync_deck(bar.deck_count)  # a pause mid-sync raises before the floor is marked: it retries
            self.sync_tries = getattr(self, "sync_tries", 0) + 1
            if ok is not None or self.sync_tries >= 2:  # nothing read (the view did not open): one more try
                self.synced_floor = self.state.floor  # then once per floor, so a misread cannot loop
                self.sync_tries = 0
            return False
        if kind == "map" and self.stop_at_map:
            self.say("map reached; stopping as asked (--stop-at-map)")
            self.finished = True
            return True
        if kind == "map":
            sig = f"map|{self.state.floor}|{self.state.hp}"
            if self.play or sig != self.last_summary:
                self.last_summary = sig
                if self.map_step(img, lines, W, H):
                    self.idle_since = time.time()
            pause(0.5)
            return False
        in_shop = self.last_room == "merchant" or (
            0 < self.state.route_pos <= len(self.state.route)
            and self.state.route[self.state.route_pos - 1]["kind"] == "merchant")
        if self.play and in_shop and kind != "map" and self.to_shop:
            pause(3.0)  # the map fades out first
            img = self.settled_frame()
            lines, W, H = self.read(img)
            if screen_kind(lines, W, H) == "map":
                return False
            self.save_shot(img, "shop_arrived")
            self.say("shop: arrived; stopping as asked, nothing bought")
            self.log(kind="stop", reason="arrived at the shop", floor=self.state.floor)
            self.finished = True
            ding()
            return True
        if self.play and in_shop and kind != "map" and self.shop_capture is not None:
            if self.shop_capture.start(self.frame):
                self.say("shop: saving screenshots to shots/shop/ while you browse (open the wares, the removal, "
                         "hover items); leave the shop when done and the bot carries on")
                ding()
            pause(1.0)
            return False
        if kind == "map" and self.shop_capture is not None and self.shop_capture.running:
            n = self.shop_capture.stop()
            self.say(f"shop: {n} screenshot(s) saved in shots/shop/")
            self.shop_capture = None  # only the next shop is captured
            self.last_room = ""
        if self.play and (kind == "shop" or (kind == "proceed" and self.shop_floor != self.state.floor
                                             and shopread.in_room(lines, W, H)
                                             and (in_shop or shopread.merchant_here(img)))):
            self.shop_step(kind, img, lines, W, H)
            self.idle_since = time.time()
            return False
        if self.play and kind == "unknown" and self.state.floor >= LAST_FLOOR and (say := last_words(lines, W, H)):
            self.say(f"after the last boss: {say.text}")
            self.live.did(f"answered the Architect: {say.text}")
            self.guard()
            inputs.click(self.win, say.center[0] / W, say.center[1] / H)
            self.remember_pointer()
            self.move(*REST)
            self.idle_since = time.time()
            pause(1.5)
            return False
        if self.play and transformed_cards(lines, H):
            self.say("the transformed cards are shown; the check mark goes on")
            self.live.did("saw the transformed cards")
            self.state.deck_stale = True  # as many cards as before, but other ones: the count alone would not tell
            self.state.save()
            self.guard()
            inputs.click(self.win, *CONFIRM)
            self.remember_pointer()
            self.move(*REST)
            pause(1.0)
            return False
        if self.play and (kind == "proceed" or kind == "reward" and low_proceed(lines, W, H)):
            btn = next((l for l in lines if l.text.strip().lower() == "proceed"), None)
            if btn is not None:
                self.say("proceed")
                self.live.did("clicked Proceed")
                self.guard()
                inputs.click(self.win, btn.center[0] / W, btn.center[1] / H)
                self.remember_pointer()
                self.move(*REST)
                pause(1.0)
                return False
        # An event option can promise a "card reward" (Brain Leech).
        # A shop has none: a click meant for one once bought a relic there.
        if kind in ("unknown", "reward") and self.shop_tries[0] != self.state.floor and (
                looks_like_event(lines, W, H) or not self.fighting and low_event(lines, W, H)):
            sig = "event|" + "|".join(sorted(o.title for r in (EVENT_REGION, LOW_EVENT) for o in read_options(lines, W, H, r)))
            if sig != "event|" and (self.play or sig != self.last_summary):
                self.last_summary = sig
                if self.event_step(img, lines, W, H):
                    self.idle_since = time.time()
                pause(0.5)
                return False
        if kind != self.last_summary:
            self.say(f"screen: {kind}" + ("" if kind in ("enemy_turn",) else " (not handled yet; waiting)"))
            self.last_summary = kind
            if kind == "unknown":
                (ROOT / "shots").mkdir(exist_ok=True)
                name = time.strftime("unknown_%Y%m%d_%H%M%S.png")
                cv2.imwrite(str(ROOT / "shots" / name), img)
                self.say(f"  saved shots/{name} (to teach this screen)")
                self.log(kind="unknown_screen", shot=name, text=" ".join(l.text for l in lines)[:300])
        if self.play and kind not in ("enemy_turn", "unknown") and time.time() - self.idle_since > 20:
            self.say("this screen needs you; stopping")
            self.last_stop = f"the {kind} screen needs a person"
            self.stuck_ding("this screen needs you")
            return True
        pause(0.6)
        return False


LOCK_FILE = Path.home() / ".stsbot.lock"  # one per user, whichever copy of the bot runs


def single_instance() -> object | None:
    """A lock so only one bot plays at a time (three once ran together with old rules): a named lock on
    Windows, a locked file elsewhere. The system frees either one when the bot ends, however it ends."""
    if sys.platform != "win32":
        import fcntl
        f = LOCK_FILE.open("w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return None
        return f
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    handle = k32.CreateMutexW(None, False, r"Local\stsbot-single-instance")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        return None
    return handle


def main(argv=None):
    ap = argparse.ArgumentParser(prog="stsbot", description="Slay the Spire 2 bot (screen pixels + OCR)")
    ap.add_argument("--play", action="store_true", help="play combat and rewards (default: advise only)")
    ap.add_argument("--turns", type=int, default=None, help="stop after this many turns")
    ap.add_argument("--no-resume", action="store_true",
                    help="stop for good when you move the mouse (default: pause, resume once it is still)")
    ap.add_argument("--still", type=float, default=5.0, help="seconds of a still mouse before resuming")
    ap.add_argument("--runs", type=int, default=None, help="start at most this many new runs (default: keep going)")
    ap.add_argument("--no-draw", action="store_true", help="do not draw a picture from images/ on each act's map")
    ap.add_argument("--no-llm", action="store_true", help="use the built-in rules instead of the local LLM")
    ap.add_argument("--stop-at-map", action="store_true", help="stop when the map is on screen (for calibration)")
    ap.add_argument("--mapping", choices=MAPPING_MODES, default="plan",
                    help="plan (whole map, guide, LLM), random, teammates (multiplayer votes), off (room by room)")
    ap.add_argument("--no-route-line", action="store_true", help="do not draw the planned route in red")
    ap.add_argument("--no-ding", action="store_true", help="no ding when the bot gets stuck")
    ap.add_argument("--model", default=None, choices=list(llm.MODELS),
                    help=f"the local Ollama model for decisions (default: {llm.MODEL})")
    ap.add_argument("--capture-shop", action="store_true",
                    help="at the next shop, wait and save screenshots while you browse it (for building the shop step)")
    ap.add_argument("--to-shop", action="store_true",
                    help="take the shortest way to a shop and stop there without buying anything")
    args = ap.parse_args(argv)
    if args.model:
        llm.MODEL = args.model
    lock = single_instance()
    if lock is None:
        sys.exit("Another stsbot is already running. Stop it first: python -m tools.stop")
    Bot(play=args.play, max_turns=args.turns, resume=not args.no_resume, still_secs=args.still,
        max_runs=args.runs, draw=not args.no_draw, use_llm=not args.no_llm, stop_at_map=args.stop_at_map,
        mapping=args.mapping, route_line=not args.no_route_line, use_ding=not args.no_ding,
        capture_shop=args.capture_shop, to_shop=args.to_shop).run()
