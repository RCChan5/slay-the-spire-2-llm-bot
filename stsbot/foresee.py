"""Which move an enemy is likely to make now, from the order of moves in context/sts2_monsters.json.

An attack number that was not read looks like "nothing attacks", and the bot then does not block. This follows each
enemy's pattern through the fight, so that a missing number can be doubted:

    fs.look(turn, seen, hp, block) -> {index of the enemy: Doubt}   # one look at a fight; seen: a Seen per enemy
    fs.coming(i) -> "Stomp 15"                                      # what that enemy does after this turn, "" if unknown

A doubt says what the pattern (or a number read earlier in the same turn) expects. What is read on screen always
wins: a clear number that does not fit the pattern makes this start again from what was read, and so does a doubted
attack that did not come (a stun, a new phase).
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field, replace

from .newer import life


@dataclass
class Seen:
    name: str
    max_hp: int
    hp: int
    damage: int = 0  # per hit, as read; 0: no attack read
    hits: int = 1
    strength: int = 0  # with its Vigor, which adds to the next attack in the same way
    sure_no: bool = False  # the tooltip said that it does something else
    x: float = 0.0  # where it stands: two enemies can have the same name and HP
    stunned: bool = False  # stunned this turn by falling to a number of HP (Plow, Shriek)

    @property
    def attacks(self) -> bool:
        return self.damage > 0


@dataclass
class Doubt:
    damage: int  # per hit, the least the possible moves deal
    hits: int
    move: str  # what the pattern says, for the log and the prompt
    source: str  # "turn": a number read earlier this turn; "pattern": the order of its moves; "digit": a lost first digit;
    # "stun": a number was read, but after its stunned turn it does something else


@dataclass
class _Track:
    options: set  # the ids of the moves it may be making now; empty: unknown
    first: Seen
    sure: bool = False  # what was read has agreed with the pattern at least once, or the fight just began
    read: Seen | None = None  # the best look this turn
    odd: bool = False  # a number read this turn fits none of its moves: the reading cannot be trusted
    did: set = field(default_factory=set)  # the moves it may have made last turn
    at: int = 0  # the turn it was last seen in


# Orders of moves that the file leaves out, as seen in real fights (Decimillipede: runs 6, 11 and 13; each part starts
# somewhere else in the circle, and again when it comes back).
ORDERS = {"decimillipede_segment": {"initial": "START", "states": {
    "START": {"type": "random", "branches": [{"to": i} for i in ("WRITHE_MOVE", "CONSTRICT_MOVE", "BULK_MOVE")]},
    "WRITHE_MOVE": {"type": "move", "next": "CONSTRICT_MOVE"},
    "CONSTRICT_MOVE": {"type": "move", "next": "BULK_MOVE"},
    "BULK_MOVE": {"type": "move", "next": "WRITHE_MOVE"}}}}


WAKES_WITH = {"lagavulin_matriarch": "SLASH_MOVE"}  # its first move once awake (runs 3, 9, 11 and 14)


STUN = "STUN_MOVE"  # what an enemy does after it was stunned by falling to a number of HP


def _order(m: dict) -> dict:
    return m.get("state_machine") or ORDERS.get(m.get("id"), {})


def _states(m: dict) -> dict:
    return _order(m).get("states") or {}


def comes_back(m: dict | None) -> int:
    """Reattach: the HP a killed part comes back with while another one lives, else 0."""
    return next((p.get("amount") or 0 for p in (m or {}).get("starting_powers") or [] if p.get("power") == "Reattach"), 0)


def _move(m: dict, i: str) -> dict:
    return next((x for x in m.get("moves") or [] if x.get("id") == i), {})


def is_attack(x: dict) -> bool:
    return any("Attack" in str(i) or "DeathBlow" in str(i) for i in x.get("intents") or [])


def _enter(m: dict, state: str | None, before: str | None = None, seen: tuple = ()) -> set:
    """The moves that can follow when this state is entered; empty if the file does not say."""
    v = _states(m).get(state)
    if v is None or state in seen:
        return set()
    if v.get("type") == "move":
        return {state}
    out = set()
    for b in v.get("branches") or []:
        if v.get("type") == "random" and b.get("repeat") == "CannotRepeat" and b.get("to") == before:
            continue
        found = _enter(m, b.get("to"), before, seen + (state,))
        if not found:
            return set()  # one way out is unknown, so all are
        out |= found
    return out


def _starts(m: dict) -> set:
    """The moves of the first turn. Scrolls of Biting each begin with another one, which only the text says (runs 19, 21
    and 22: an attack for 14 was counted that did not come)."""
    if re.search(r"starts at a different move", " ".join(m.get("pattern") or []), re.I):
        return {i for i, v in _states(m).items() if v.get("type") == "move" and i != STUN}
    return _enter(m, _order(m).get("initial"))


def _after(m: dict, options: set) -> set:
    out = set()
    for i in options:
        found = _enter(m, _states(m).get(i, {}).get("next"), i)
        if not found:
            return set()
        out |= found
    return out


def _fits(m: dict, i: str, s: Seen) -> bool:
    """Whether the number read can be this move. Strength, Weak and Vulnerable change it, so the bounds are wide."""
    x = _move(m, i)
    if not is_attack(x):
        return False
    if not x.get("damage"):
        return True
    low = int(x["damage"] * 0.7) - 1
    high = max(x["damage"], x.get("damage_asc") or 0) + s.strength
    same = s.hits >= x["hits"] if x.get("grows") else (x.get("hits") or 1) == s.hits
    return same and low <= s.damage and (bool(x.get("damage_growth")) or s.damage <= int((high + 2) * 1.5))


def _exactly(m: dict, i: str, damage: int, hits: int) -> bool:
    """Whether a number is just what this move shows, plain or changed by Vulnerable and Weak. Strength is not looked at:
    with it the number differs, and a tooltip tells."""
    x = _move(m, i)
    if not is_attack(x) or not x.get("damage") or x.get("grows") or x.get("damage_growth") or (x.get("hits") or 1) != hits:
        return False
    return any(damage == int(d * k) for d in (x["damage"], x.get("damage_asc") or x["damage"]) for k in (1, 1.5, 0.75, 1.125))


def whole_number(m: dict, options: set, s: Seen) -> int:
    """The number an attack must show if what was read is the end of it, or 0. Byrdonis' 17 and 19 were read as 7 and 9 in
    nearly every fight, and the bot blocked for that."""
    if not 0 < s.damage < 10 or any(_fits(m, i, s) for i in options):
        return 0
    fit = [n for n in range(10 + s.damage, 100, 10) if any(_fits(m, i, replace(s, damage=n)) for i in options)]
    shown = {(_move(m, i).get("damage") or 0) + s.strength for i in options}
    if any(n in shown for n in fit):
        return next(n for n in fit if n in shown)
    # Changed by Weak, or by Strength that was not read: only if it attacks for sure.
    return fit[0] if fit and all(is_attack(_move(m, i)) for i in options) else 0


def _all_that_fit(m: dict, s: Seen) -> set:
    return {i for i in _states(m) if _states(m)[i].get("type") == "move" and _fits(m, i, s)}


def expected(m: dict, options: set, strength: int = 0) -> tuple[int, int, str] | None:
    """(damage per hit, hits, names) of the weakest of these moves if every one of them attacks, else None."""
    moves = [_move(m, i) for i in options]
    if not moves or not all(is_attack(x) for x in moves):
        return None
    known = [x["damage"] for x in m.get("moves") or [] if x.get("damage") and is_attack(x)]
    sizes = [((x.get("damage") or max(known, default=10)) + strength, x.get("hits") or 1) for x in moves]
    dmg, hits = min(sizes, key=lambda s: s[0] * s[1])
    return dmg, hits, " or ".join(sorted({str(x.get("name") or x["id"]) for x in moves}))


@dataclass
class Foresight:
    monster: object  # name -> the monster's entry in the file, or None (context.monster)
    turn: int = 0
    tracks: list = field(default_factory=list)
    now: dict = field(default_factory=dict)  # index of the enemy in the last look -> its track
    last: tuple = (0, 0, 0, 0)  # the last look: HP, block, attacks read, attacks expected

    def _begin(self, s: Seen, turn: int, missed: bool = False) -> _Track:
        m = self.monster(s.name) or {}
        fresh = life(m, s.max_hp)[1]  # its next life has moves of its own
        start = _enter(m, fresh) if fresh else _starts(m)
        opts = start if turn == 1 or fresh or comes_back(m) else set()  # a part that came back starts anew
        if missed and not opts:  # Whispering Earring plays turn 1 by itself: one move further
            opts = _after(m, start)
        return _Track(opts, s, sure=bool(opts))

    def _close(self, t: _Track, lost_more: bool | None) -> None:
        """The enemies acted: move on to the next turn. lost_more: whether HP was lost that nothing read explains."""
        m = self.monster(t.first.name) or {}
        r = t.read
        if r is not None and r.attacks:
            fit = {i for i in t.options if _fits(m, i, r)}
            t.sure = bool(fit)
            t.options = fit or _all_that_fit(m, r)
        elif r is not None and t.options:
            quiet = {i for i in t.options if not is_attack(_move(m, i))}
            if r.sure_no or lost_more is False:  # it did not attack
                t.options, t.sure = quiet, bool(quiet)
            elif quiet and not lost_more:
                t.sure |= quiet == t.options  # no attack was expected and none was seen: that agrees too
                t.options = quiet
        t.did = t.options if t.sure else set()
        t.options = _after(m, t.options)
        t.read, t.odd = None, False

    def _track(self, s: Seen, turn: int, missed: bool) -> _Track:
        for t in self.tracks:
            if t.first.max_hp == s.max_hp and t.first.name == s.name and abs(t.first.x - s.x) < 0.04:
                if turn - t.at > 1 and comes_back(self.monster(s.name)):  # it was dead: its order starts anew
                    self.tracks.remove(t)
                    break
                t.at = turn
                return t
        t = self._begin(s, turn, missed)
        t.at = turn
        self.tracks.append(t)
        return t

    def _unexplained(self, hp: int) -> bool | None:
        """Whether the enemies' last turn cost HP that the attacks read then do not explain. None: cannot be told,
        because block would have hidden it."""
        before, block, read, wanted = self.last
        lost = before - hp
        if lost > max(0, read - block) + 2:
            return True
        return False if block < wanted else None

    def look(self, turn: int, seen: list[Seen], hp: int, block: int) -> dict[int, Doubt]:
        """Called at every look at the fight; hp and block are the player's."""
        if turn < self.turn or turn > self.turn + 1 or not self.tracks:
            self.tracks = []
        elif turn == self.turn + 1:
            more = self._unexplained(hp)
            for t in self.tracks:
                self._close(t, more)
        missed = turn == 2 and not self.tracks  # nothing was looked at on turn 1
        self.turn = turn
        self.now = {}
        out = {}
        for i, s in enumerate(seen):
            if s.hp <= 0 or not s.name:
                continue
            t = self.now[i] = self._track(s, turn, missed)
            m = self.monster(s.name)
            if s.stunned and not s.attacks and m and STUN in _states(m):
                t.options, t.sure, t.read, t.odd = {STUN}, True, s, False  # not the attack shown before it was hit
                continue
            if s.attacks and self.after_stun(i):
                # Terror Eel: TERROR has no damage, but its Vigor's number was read as an attack (9 fights of 9)
                out[i] = Doubt(0, 1, self.after_stun(i), "stun")
                s = seen[i] = replace(s, damage=0, hits=1)
            whole = whole_number(m, t.options, s) if m and t.sure and s.attacks else 0
            if whole:
                out[i] = Doubt(whole, s.hits, "a number that ends in what was read", "digit")
                s = seen[i] = replace(s, damage=whole)
            if s.attacks or s.sure_no:
                t.odd |= bool(s.attacks and m and t.sure and t.options and not any(_fits(m, k, s) for k in t.options))
                t.read = s
                continue
            if t.read is not None and t.read.attacks:
                # The number of the bot's own hit, floating over the enemy, has been read as an attack too: only a
                # number that one of the moves it may be making explains is kept.
                # One that fits is not believed either after one that cannot be, if a move without an attack is possible
                # (Knowledge Demon, run 7: 82, then 15, then nothing; it did not attack).
                quiet = t.odd and any(not is_attack(_move(m, k)) for k in t.options) if m else False
                if m and not quiet and any(_fits(m, k, t.read) for k in t.options):
                    out[i] = Doubt(t.read.damage, t.read.hits, "the number read earlier this turn", "turn")
                continue
            t.read = t.read or s
            want = expected(m, t.options, s.strength) if m and t.sure else None
            if want:
                out[i] = Doubt(*want, "pattern")
        read = sum(s.damage * s.hits for s in seen if s.hp > 0)
        self.last = (hp, block, read, read + sum(d.damage * d.hits for d in out.values() if d.source != "digit"))
        return out

    def peek(self, turn: int, seen: list[Seen], hp: int, block: int) -> "Foresight":
        """What look() would make of this, in a copy: nothing is remembered."""
        f = copy.copy(self)
        f.tracks = copy.deepcopy(self.tracks)
        f.look(turn, seen, hp, block)
        return f

    def shows(self, i: int, damage: int, hits: int) -> bool:
        """Whether this enemy's order of moves, which has fitted so far, has an attack now that shows just this number."""
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        return bool(m and t.sure and any(_exactly(m, k, damage, hits) for k in t.options))

    def after_stun(self, i: int) -> str:
        """The name of the move that follows its stunned turn, if that move is no attack, else ""."""
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        if not m or not t.sure or t.did != {STUN} or not t.options or any(is_attack(_move(m, k)) for k in t.options):
            return ""
        return " or ".join(sorted(str(_move(m, k).get("name") or k) for k in t.options))

    def quiet(self, i: int) -> bool:
        """Whether no move it may be making now is an attack, by an order of moves that has fitted so far."""
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        return bool(m and t.sure and t.options and not any(is_attack(_move(m, k)) for k in t.options))

    def states(self, i: int) -> set:
        """The moves this enemy may be making now; empty if unknown."""
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        if not m or not t.sure:
            return set()
        r = t.read
        if r is not None and r.attacks:
            return {k for k in t.options if _fits(m, k, r)} or _all_that_fit(m, r)
        return set(t.options)

    def gained(self, turn: int, name: str, max_hp: int, x: float) -> list[tuple[str, int]]:
        """The powers (name, amount) this enemy gave itself with its last move, if that move is known. Works before
        and after the first look at the turn."""
        return [(q["power"], q.get("amount") or 0) for q in self._last_move(turn, name, max_hp, x)
                if q.get("type") == "apply_power" and q.get("target") == "self" and q.get("power")]

    def walled(self, turn: int, name: str, max_hp: int, x: float) -> int:
        """The block it gave itself with that move."""
        return sum(q.get("amount") or 0 for q in self._last_move(turn, name, max_hp, x)
                   if q.get("type") == "gain_block" and q.get("target") == "self")

    def _last_move(self, turn: int, name: str, max_hp: int, x: float) -> list[dict]:
        """What its last move did, if that move is known."""
        m = self.monster(name) if name else None
        t = next((t for t in self.tracks if t.first.max_hp == max_hp and t.first.name == name
                  and abs(t.first.x - x) < 0.04), None)
        if not m or t is None or not t.sure or turn - self.turn not in (0, 1):
            return []
        did = t.did
        if turn == self.turn + 1:  # not looked at yet this turn: its move of the turn before is still the current one
            r = t.read
            did = {k for k in t.options if (_fits(m, k, r) if r is not None and r.attacks else not is_attack(_move(m, k)))}
        if len(did) != 1:
            return []
        return _move(m, next(iter(did))).get("effects") or []

    def two_things(self, i: int) -> bool:
        """Whether a move it may be making now is an attack and something else as well: two intents side by side."""
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        return any(is_attack(x) and len(x.get("intents") or []) > 1 for x in (_move(m, k) for k in self.states(i))) if m else False

    def given(self) -> list[tuple[str, int]]:
        """The powers (name, amount) that the enemies' last moves put on the player, where the move is known."""
        return [(q["power"], q.get("amount") or 0) for t in self.now.values() if t.sure and len(t.did) == 1
                for q in _move(self.monster(t.first.name) or {}, next(iter(t.did))).get("effects") or []
                if q.get("type") == "apply_power" and q.get("target") == "player" and q.get("power")]

    def coming(self, i: int) -> str:
        t = self.now.get(i)
        m = self.monster(t.first.name) if t else None
        after = _after(m, self.states(i)) if m else set()
        parts = []
        for k in sorted(after):
            x = _move(m, k)
            hits = f" x{x['hits']}" if (x.get("hits") or 1) > 1 else ""
            what = f"attack for {x['damage']}{hits}" if x.get("damage") else "attack" if is_attack(x) else "no attack"
            parts.append(f"{x.get('name') or k} ({what})")
        return " or ".join(parts) if len(parts) <= 3 else ""
