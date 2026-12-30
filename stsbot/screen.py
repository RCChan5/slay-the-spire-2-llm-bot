"""Read a game screen from OCR lines: which screen it is, and for combat the full state.

All positions are fractions of the window (measured at 2562x1440, 16:9), so other 16:9 sizes work too.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .relicrules import NONE, Rules
from .cards import Effects
from .ocr import Line

FRAC = re.compile(r"^(\d{1,3})\s*/\s*(\d{1,3})$")
DIGITS = re.compile(r"^\d{1,3}$")
INTENT = re.compile(r"^(\d{1,3})\s*(?:[xX×]\s*(\d{1,2}))?$")
NOT_CARD_NAMES = {"end", "turn", "attack", "skill", "power", "curse", "status", "enemy"}
# First words of card text: when a card is raised its text can land where names are read.
TEXT_WORDS = {"deal", "deals", "gain", "apply", "draw", "exhaust", "lose", "whenever", "play", "add", "upgrade"}


@dataclass
class Card:
    name: str
    cost: int | None
    x: float  # name's center, fractions of the window
    y: float
    effects: Effects | None = None
    x_cost: bool = False  # costs X: spends all energy, its effect repeats once per energy spent
    bound: bool = False  # Chains of Binding: only one Bound card can be played each turn

    @property
    def grab_point(self) -> tuple[float, float]:
        """Where to press to pick the card up: on its art, below the name."""
        return self.x, min(0.97, self.y + 0.07)


@dataclass
class Enemy:
    hp: int
    max_hp: int
    x: float  # health bar center
    y: float
    intent_damage: int = 0
    intent_hits: int = 1
    intent_text: str = ""
    intent_pos: tuple[float, float] | None = None  # the intent number, if any
    intent_attack: bool | None = None  # None until the icon or tooltip says
    block: int = 0
    statuses: dict[str, int] = field(default_factory=dict)
    status_slots: list[tuple[float, float, int]] = field(default_factory=list)  # stack number x, y, count
    coming: str = ""  # what its order of moves says it does next turn (foresee.py)
    doubt: str = ""  # why it counts as attacking although no attack was read
    woken: bool = False  # it was asleep earlier in this fight
    after_stun: str = ""  # the move without an attack that follows its stunned turn, when that is now
    stunned: bool = False  # it fell to its Plow or Shriek this turn: it does nothing

    @property
    def body_point(self) -> tuple[float, float]:
        # Just above the health bar is on the body of every enemy, small or tall.
        return self.x, self.y - 0.07

    @property
    def drop_points(self) -> list[tuple[float, float]]:
        """Where to release a targeted card, best first; the next ones are tried if a drop misses."""
        return [self.body_point, (self.x, self.y - 0.035), (self.x, self.y - 0.14), (self.x, self.y - 0.22)]

    @property
    def incoming(self) -> int:
        if self.intent_attack is False:
            return 0
        return self.intent_damage * self.intent_hits


SMOGGY = 1  # Skills a turn with Smoggy (Living Fog)
SLOTH = 3  # cards a turn with Sloth. The number on its icon is how many were played, and there is no icon at 0.
NORMALITY = 3  # the curse Normality in hand: no more cards than this in a turn


@dataclass
class Combat:
    hp: int
    max_hp: int
    block: int
    energy: int
    max_energy: int
    turn: int
    hand: list[Card] = field(default_factory=list)
    enemies: list[Enemy] = field(default_factory=list)
    player_x: float = 0.25
    statuses: dict[str, int] = field(default_factory=dict)
    status_slots: list[tuple[float, float, int]] = field(default_factory=list)
    player_y: float = 0.698  # the height of the player's health bar
    tender: bool = False  # each card played lowers Strength and Dexterity by 1 until the end of the turn
    double_in: int | None = None  # turns until the next block card is doubled (0: now, None: never; turnwatch.py)
    unmovable: bool = False  # Unmovable is in play: the first block card of each turn is doubled
    guarded: bool = False  # a card has given block this turn
    double_by: int = 2  # what that card's block is multiplied by (4: Pael's Legion and Vambrace together)
    double_every: int = 0  # turns that doubling then sleeps (0: it does not come back)
    relics: Rules = NONE  # what the relics do in a fight (relicrules.py)
    attacks: int = 0  # Attacks, Skills and all cards played this turn, and Powers this fight
    skills: int = 0
    played: int = 0
    powers: int = 0
    exhausted: bool = False  # a card was exhausted this turn
    ashes: int = 0  # cards exhausted this fight, as far as they were counted
    hurt: bool = False  # a card has cost HP this turn
    sheltered: bool = False  # Colossus was played this turn
    reflect: int = 0  # Flame Barrier: damage to an attacker for each of its hits this turn
    down: list[int] = field(default_factory=list)  # killed parts that come back (Reattach): in how many turns
    rage: int = 0  # block for each Attack until the end of the turn (Rage was played)
    bound_used: bool = False  # this turn's one Bound card was played
    wither: int = 0  # Withering Presence: what a Wither in hand does at the end of the turn (0: no such enemy)
    withered: int = 0  # cards played since the last Wither: the sixth brings the next one
    gas: int = 0  # what a Gas Bomb that was not read does at the end of this turn (Living Fog)
    facing: int | None = None  # the enemy the player looks at, where those behind hit harder (Back Attack); None: not known

    @property
    def burns(self) -> int:
        """The damage at the end of this turn that no enemy's intent shows and block stops: Infection, Burn or Wither in hand,
        a Gas Bomb, Constrict, Disintegration."""
        if not any(e.hp > 0 for e in self.enemies):
            return 0
        bound = any(e.hp > 0 and "Constricts" in e.statuses for e in self.enemies)
        return (sum(h.effects.end_hurt for h in self.hand if h.effects) + self.gas + self.statuses.get("Disintegration", 0)
                + (self.statuses.get("Constrict", 0) if bound else 0))

    @property
    def coming(self) -> int:
        """All the damage of this turn that block stops."""
        return sum(e.incoming for e in self.enemies if e.hp > 0) + self.burns

    @property
    def plays_left(self) -> int:
        """How many more cards the game lets the player play this turn (99: any number)."""
        most = [n for n in (self.relics.most_cards, SLOTH if self.statuses.get("Sloth") else 0,
                            NORMALITY if any(c.name.startswith("Normality") for c in self.hand) else 0,
                            1 if self.statuses.get("Ringing") else 0) if n]
        return max(0, min(most) - self.played) if most else 99

    @property
    def skills_left(self) -> int:
        """How many more Skills can be played this turn (99: any number)."""
        return max(0, SMOGGY - self.skills) if self.statuses.get("Smoggy") else 99

    def summary(self) -> str:
        hand = ", ".join(f"{c.name}({c.cost})" for c in self.hand)

        def st(d):
            return (" " + ",".join(f"{k} {v}" for k, v in d.items())) if d else ""

        foes = "; ".join(f"{e.hp}/{e.max_hp}" + (f" block {e.block}" if e.block else "") + st(e.statuses)
                         + f" intent {e.incoming}" + (f"={e.intent_damage}x{e.intent_hits}" if e.intent_hits > 1 else "")
                         + ("" if e.intent_attack is not False or not e.intent_pos else " (not an attack)")
                         for e in self.enemies)
        return (f"turn {self.turn}  HP {self.hp}/{self.max_hp} block {self.block}{st(self.statuses)}  energy "
                f"{self.energy}/{self.max_energy}  hand [{hand}]  enemies [{foes}]")


def _frac(lines: list[Line], W: int, H: int):
    for l in lines:
        cx, cy = l.center
        yield l, cx / W, cy / H


FIRE = re.compile(r"what\s*shall", re.I)
CHOICE = re.compile(r"choose\s*a\s*card(?!\s*to)")


def without_campfire(lines: list[Line]) -> list[Line]:
    """The lines of a screen that opened over the campfire, without what shows through from behind (run 23: the reward of
    Dream Catcher was taken for the campfire twice, 90 s and 4 minutes)."""
    if not any(FIRE.search(l.text) for l in lines):
        return lines
    return [l for l in lines if not FIRE.search(l.text)
            and l.text.strip().lower() not in ("rest", "smith", "lift", "dig", "cook", "clone", "hatch", "mend", "toke")]


def screen_kind(lines: list[Line], W: int, H: int) -> str:
    texts = " | ".join(l.text for l in lines).lower()
    # The pause menu lets the screen behind it show through, so it comes first.
    if any(l.text.strip().lower() == "resume" for l in lines) and re.search(r"give up|save (and|&) quit", texts):
        return "paused"
    corner = " ".join(l.text for l, fx, fy in _frac(lines, W, H) if fx > 0.8 and 0.76 < fy < 0.88).lower()
    if re.search(r"\bend\b", corner) and "turn" in corner:
        return "combat"
    if "enemy" in corner or re.search(r"enemy turn", texts):
        return "enemy_turn"
    if re.search(r"what.?s\s*inside", texts):  # an opened treasure chest with its relic
        return "treasure_open"
    # "What shall I do?" (OCR sometimes drops the I). It shows through the card that Dream Catcher gives after a rest.
    if FIRE.search(texts) and not (CHOICE.search(texts) or "loot!" in texts):
        return "campfire"
    # The lists say it at the very bottom; higher up it is an event's option ("Choose a card to Transform.", Symbiote).
    bottom = " | ".join(l.text for l, fx, fy in _frac(lines, W, H) if fy > 0.85).lower()
    if "card to upgrade" in bottom:
        return "upgrade_select"
    if "card to remove" in bottom:  # this one takes a card away
        return "remove_select"
    if CHOICE.search(texts):
        return "card_choice"
    # "Mugged..." is the title when a thief got away with gold (Gremlin Merc, run 9).
    if "loot!" in texts or texts.startswith("loot") or " | loot" in texts or re.search(r"(^|\| )mugged\b", texts):
        return "loot"
    if "legend" in texts and "unknown" in texts:
        return "map"
    # A new profile has no Compendium yet, but Multiplayer, Timeline and Quit are there from the start.
    if ("compendium" in texts or ("multiplayer" in texts and "timeline" in texts and "quit" in texts)) and (
            "singleplayer" in texts or "continue" in texts):
        return "main_menu"
    if "standard" in texts and "daily" in texts and "custom" in texts:
        return "mode_select"
    words = {l.text.strip().lower() for l in lines}
    if words & {"ironclad", "silent", "defect", "regent", "necrobinder", "the ironclad", "the silent",
                "the defect", "the regent", "the necrobinder"}:  # the big name, read as one or two lines
        return "char_select"
    end = re.compile(r"\b(vanquished|consciousness fades|defeat|victory|game over|you died|slain|conquered|"
                     r"inadequately prepared)\b")
    # With HP left only a short line of its own counts: an event told of insects "sensing defeat" (Bugslayer).
    alive = any((m := FRAC.match(l.text.strip())) and int(m.group(1)) > 0 for l, fx, fy in _frac(lines, W, H)
                if fy < 0.06 and fx < 0.2)
    if any(end.search(w) and (not alive or len(w.split()) <= 3) for w in words | ({texts} if not alive else set())) or any(
            re.fullmatch(r"defeated\W*", w) for w in words):
        return "game_over"
    # The title changes ("Desecrated", "Defeated!"), the buttons do not. An event's options stand further right.
    # "Main Menu" comes with the run's points, so with many lines; "Continue" could be a button of something else then.
    low = {l.text.strip().lower().rstrip(".!") for l, fx, fy in _frac(lines, W, H) if 0.4 < fx < 0.6 and fy > 0.7}
    dead = any((m := FRAC.match(l.text.strip())) and int(m.group(1)) == 0 for l, fx, fy in _frac(lines, W, H)
               if fy < 0.06 and fx < 0.2)  # "Devastation" came with ten lines
    if "main menu" in low or ("continue" in low and (dead or len(lines) <= 8)):
        return "game_over"
    if "neow" in texts and not re.search(r"\bproceed\b", texts):
        return "neow"
    if re.search(r"\breward", texts):
        return "reward"
    if re.search(r"\bproceed\b", texts):
        return "proceed"
    return "unknown"


FLOATING = 10  # a Gas Bomb (7 or 8 HP) hangs in the air: its bar is at 0.541, the others' near 0.67 (Living Fog, run 23)


def read_combat(lines: list[Line], W: int, H: int) -> Combat | None:
    hp = max_hp = energy = max_energy = None
    turn = 0
    bars: list[tuple[int, int, float, float]] = []
    digits: list[tuple[int, float, float]] = []
    names: list[tuple[str, float, float]] = []
    for l, fx, fy in _frac(lines, W, H):
        t = l.text.strip()
        m = FRAC.match(t)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if fy < 0.06 and fx < 0.2 and hp is None:
                hp, max_hp = a, b  # top bar
            elif 0.74 < fy < 0.88 and fx < 0.14:
                energy, max_energy = a, b  # energy orb
            elif 0.55 < fy < 0.78 or 0.5 < fy and 0.4 < fx and b <= FLOATING:
                bars.append((a, b, fx, fy))
            continue
        mt = re.match(r"^(?:End\s*)?Turn\s*(\d+)", t, re.I)
        if mt and fx > 0.8:
            turn = int(mt.group(1))
            continue
        if fx > 0.8 and 0.76 < fy < 0.88:
            if DIGITS.match(t):
                turn = int(t)  # the turn number read apart from "End Turn"
            continue
        if DIGITS.match(t) or INTENT.match(t):
            digits.append((t, fx, fy))
            continue
        if 0.76 < fy < 0.93 and 0.18 < fx < 0.84 and re.match(r"^[A-Za-z][A-Za-z' !\-]{2,}(?:\+\d{0,2})?$", t):  # Wither+2
            if t.lower() not in NOT_CARD_NAMES and t.split()[0].lower() not in TEXT_WORDS:
                names.append((t, fx, fy))
    if energy is None or hp is None:
        return None

    # The player's bar shows the same HP as the top bar. It is not always the leftmost: Crusher stands left of the
    # player (run 16). Only when no bar fits, because it was misread, is it the leftmost.
    bars.sort(key=lambda b: b[2])
    player_x, bar_y = 0.25, 0.698
    enemies: list[Enemy] = []
    own = next((b for b in bars if b[:2] == (hp, max_hp)), None) or next((b for b in bars if b[1] == max_hp and b[2] < 0.6), None)
    if own is None and bars and bars[0][2] < 0.45:
        if bars[0][2] > 0.21:  # the player stands at 0.25 to 0.33
            own = bars[0]
        else:  # Crusher (0.18): the player is in the middle, their bar was not read
            player_x, bar_y = 0.5, 0.68
    if own is not None:
        player_x, bar_y = own[2:]
        bars.remove(own)
    for a, b, fx, fy in bars:
        enemies.append(Enemy(a, b, fx, fy))

    block = 0
    player_slots: list[tuple[float, float, int]] = []  # below 100: "Strength 850" was a misread (run 21)
    for t, fx, fy in digits:
        # Block stands beside the bar, a status icon's number below it (a boss's zoomed-out fight has both higher up).
        if DIGITS.match(t) and abs(fy - bar_y) < 0.02 and player_x - 0.13 < fx < player_x - 0.04:
            block = int(t)
        elif DIGITS.match(t) and int(t) < 100 and fy - bar_y > 0.02 and (0.712 < fy < 0.765 or 0.025 < fy - bar_y < 0.05) and abs(fx - player_x) < 0.1:
            player_slots.append((fx, fy, int(t)))

    # Enemy block (shield number left of the bar) and status stacks (small numbers under it).
    for t, fx, fy in digits:
        if not DIGITS.match(t) or not enemies:
            continue
        e = min(enemies, key=lambda e: abs(e.x - fx))
        right = min((o for o in enemies if o.x > fx), key=lambda o: o.x, default=None)
        if abs(fy - e.y) < 0.02 and e.x - 0.12 < fx < e.x - 0.035:
            e.block = int(t)
        elif right is not None and right is not e and abs(fy - right.y) < 0.02 and right.x - 0.2 < fx < right.x - 0.12:
            right.block = int(t)  # a very wide bar (Slumbering Beetle): its shield is nearer to the neighbour
        elif (0.712 < fy < 0.765 and abs(fx - e.x) < 0.1) or (0.025 < fy - e.y < 0.05 and abs(fx - e.x) < 0.18):
            # under its bar: some bars sit higher than usual, and long ones have icons far from their middle
            e.status_slots.append((fx, fy, int(t)))

    assign_intents(enemies, digits)

    # Cards: each name with the cost gem just left of it and a little higher.
    # A two-word name can come back as two words side by side ("Battle", "Trance"): join them.
    names.sort(key=lambda n: n[1])
    joined: list[tuple[str, float, float]] = []
    for name, fx, fy in names:
        if joined and fx - joined[-1][1] < 0.045 and abs(fy - joined[-1][2]) < 0.02:
            pn, px, py = joined[-1]
            joined[-1] = (f"{pn} {name}", (px + fx) / 2, (py + fy) / 2)
        else:
            joined.append((name, fx, fy))
    names = joined
    hand: list[Card] = []
    for name, fx, fy in sorted(names, key=lambda n: n[1]):
        cost = None
        best_d = 9.0
        for t, dx, dy in digits:
            if DIGITS.match(t) and -0.09 < dx - fx < -0.01 and -0.05 < dy - fy < 0.04 and dy > 0.74:
                d = abs(dx - fx) + abs(dy - fy)
                if d < best_d:
                    best_d, cost = d, int(t)
        hand.append(Card(name, cost, fx, fy))
    # A cost gem that was not read: another copy of the card in hand tells it.
    for c in hand:
        if c.cost is None:
            c.cost = next((o.cost for o in hand if o.name == c.name and o.cost is not None), None)
    return Combat(hp, max_hp, block, energy, max_energy, turn, hand, enemies, player_x, status_slots=player_slots, player_y=bar_y)


def settle_slots(enemies: list[Enemy]) -> None:
    """Status icons start at the left end of their owner's bar. A very wide bar (Slumbering Beetle) has them nearer
    to its left neighbour: a row of icons that starts right of an enemy's middle belongs to the next enemy."""
    row = sorted((e for e in enemies if e.hp > 0), key=lambda e: e.x)
    for e, after in zip(row, row[1:]):
        slots, last, moving = sorted(e.status_slots), None, False
        for s in slots:
            if last is None or s[0] - last > 0.05:  # a new row of icons
                moving = s[0] > e.x + 0.03
            last = s[0]
            if moving:
                e.status_slots.remove(s)
                if all(abs(s[0] - o[0]) > 0.01 for o in after.status_slots):
                    after.status_slots.append(s)


def assign_intents(enemies: list[Enemy], digits: list[tuple[str, float, float]]):
    """Intent numbers sit above each enemy, next to the intent icon. digits: (text, fx, fy)."""
    for e in enemies:
        if e.intent_pos is not None:
            continue
        best = None
        for t, fx, fy in digits:
            m = INTENT.match(t.strip())
            if m and abs(fx - e.x) < 0.07 and 0.12 < fy < e.y - 0.08:
                if best is None or fy > best[2]:
                    best = (m, fx, fy)
        if best:
            e.intent_damage = int(best[0].group(1))
            e.intent_hits = int(best[0].group(2) or 1)
            e.intent_pos = (best[1], best[2])


# Words of a power's text beside the intent that would make it an attack
OF_POWERS = re.compile(r"attack damage by|by an attack|attacks deal|attacks for \d+ turns?", re.I)


def parse_intent_tooltip(text: str) -> tuple[bool | None, int, int]:
    """(is an attack, damage per hit, hits) from an intent tooltip. None instead of yes or no if the text does not
    say: an unread tooltip once counted as "not an attack", and the bot died without blocking."""
    if re.search(r"\bdoing\s*nothing\b|\bsleeping\b", text, re.I):  # its powers' texts may name attacks and damage
        return False, 0, 1
    text = OF_POWERS.sub(" ", text)
    # Only what it intends counts: beside it may stand the tooltip of a power ("Increases attack damage by 2.", which
    # made the Knowledge Demon attack when it did not).
    m = re.search(r"\bintends?|\bto\s+attack\b|\battack\s*for\b", text, re.I)  # "intends" may be cut off
    if m is None:
        return None, 0, 1
    says = text[m.start():]
    # "for N" first: beside it may stand a power's text ("Steam Eruption ... deals 51 damage", Waterfall Giant)
    dmg = re.search(r"\bfor\s*(\d+)\b(?!\s*turns?)()", says) or re.search(r"(?<!deals )()\b(\d+)\s*damage", says, re.I)
    attack = bool(dmg or re.search(r"\battack|\bintends?\s*to\s*At{0,2}\b", says, re.I)
                  or re.search(r"\bAggressive\s*This\s*enemy", text, re.I))  # cut off: "Aggressive This enemy intends to At"
    hits = re.search(r"(\d+)\s*times", says)
    return attack, int(dmg.group(1) or dmg.group(2)) if dmg else 0, int(hits.group(1)) if hits else 1


def join_text(lines: list[Line], H: int, tol: float = 0.009) -> str:
    """Words read apart back into reading order: rows top to bottom, words left to right."""
    rows: list[list[Line]] = []
    for l in sorted(lines, key=lambda l: l.center[1]):
        if rows and abs(l.center[1] - rows[-1][0].center[1]) <= tol * H:
            rows[-1].append(l)
        else:
            rows.append([l])
    return " ".join(" ".join(w.text for w in sorted(r, key=lambda w: w.box[0])) for r in rows)


@dataclass
class Offer:
    name: str
    cost: int | None
    kind: str
    text: str
    x: float
    y: float


def last_row(lines: list[Line], offers: list[Offer], W: int, H: int) -> list[Offer]:
    """The names of a grid's row that is cut off at the bottom, where no card shows its kind: one row further down than
    the others, in their columns."""
    ys = sorted(o.y for o in offers)
    if not ys or ys[-1] - ys[0] < 0.2:
        return []
    split = (ys[0] + ys[-1]) / 2  # two rows are whole; the middle one of each, as a card under the pointer stands higher
    upper, lower = [v for v in ys if v < split], [v for v in ys if v >= split]
    y = 2 * lower[len(lower) // 2] - upper[len(upper) // 2]
    out = []
    for l, fx, fy in _frac(lines, W, H):
        if (abs(fy - y) < 0.02 and re.search(r"[A-Za-z]{3}", l.text) and any(abs(fx - o.x) < 0.03 for o in offers)
                and not re.search(r"choose", l.text, re.I)):
            out.append(Offer(l.text.strip(), None, "", "", fx, fy))
    return sorted(out, key=lambda o: o.x)


def read_card_choice(lines: list[Line], W: int, H: int) -> list[Offer]:
    """The cards on a "Choose a Card" screen, left to right, with their full text."""
    title = next((l for l in lines if re.search(r"choose\s*a\s*card", l.text, re.I)), None)  # "Choose acard"
    if title is None:
        return []
    ty = title.center[1] / H
    kinds = [(l, fx, fy) for l, fx, fy in _frac(lines, W, H)
             if l.text.strip().lower() in ("attack", "skill", "power", "curse", "status")]  # title may be above or below
    offers: list[Offer] = []
    for kl, kx, ky in sorted(kinds, key=lambda k: k[1]):
        name_l = None
        cost = None
        body: list[Line] = []
        for l, fx, fy in _frac(lines, W, H):
            if l is kl or abs(fx - kx) > 0.065:
                continue
            if ky - 0.2 < fy < ky - 0.1:
                if DIGITS.match(l.text.strip()) or re.match(r"^\d\D?$", l.text.strip()):
                    cost = int(l.text.strip()[0])
                elif re.search(r"[A-Za-z]{3}", l.text) and (name_l is None or l.center[1] > name_l.center[1]):
                    name_l = l  # the lowest: in a grid the last words of the card above stand over the name
            elif ky + 0.01 < fy < ky + 0.16 and not FRAC.match(l.text.strip()):
                body.append(l)
        if name_l is None:
            continue
        nx, ny = name_l.center
        offers.append(Offer(name_l.text.strip(), cost, kl.text.strip().capitalize(), join_text(body, H),
                            nx / W, ny / H))
    return offers
