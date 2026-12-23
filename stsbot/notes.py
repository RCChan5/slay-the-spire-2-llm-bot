"""What Qwen4 is told about the run so far. Every question to the LLM starts from nothing, so the bot keeps short
notes and adds them: in a fight the turns before this one and the cards already played, and for every decision
how the run's fights went and the last picks.

The notes are facts the bot saw, never the LLM's own conclusions. HP is read from the top bar, which is reliable;
an attack read from an enemy's intent sometimes is not, so it is only kept when the HP lost afterwards agrees.
They are saved with the run (data/run.json), so a restart keeps them, and a new run starts without any.
"""

from __future__ import annotations

from collections import Counter

from . import context as cx, ideas

TURNS_SHOWN = 3  # the last turns of this fight
FIGHTS_SHOWN = 3
PICKS_SHOWN = 3
CHOICES_SHOWN = 2
# The most the notes may add to a question. Kept small: a longer question makes the model think longer, and 5 of 53
# fight questions already ran into the limit, 20 s then (measured on the Mac, 2026-12-22, before there were notes).
RUN_CHARS = 700
FIGHT_CHARS = 700


def _short(text, n: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:.") + "..."


def _group(names: list[str]) -> str:
    """["Nibbit", "Nibbit", "Fogmog"] -> "2x Nibbit, Fogmog"."""
    return ", ".join(f"{n}x {name}" if n > 1 else name for name, n in Counter(names).items())


def _capped(head: str, lines: list[str], limit: int) -> list[str]:
    """The lines that fit, the most important first."""
    out, used = [], len(head)
    for l in lines:
        if used + len(l) > limit:
            break
        out.append(l)
        used += len(l) + 1
    return ["", head] + out if out else []


def _turns(n: int) -> str:
    return f"{n} turn" + ("" if n == 1 else "s")


class Notes:
    def __init__(self, data: dict | None = None):
        d = data if isinstance(data, dict) else {}
        self.fight: dict | None = d.get("fight")  # the current fight, or the last one ("over")
        self.fights: list[dict] = d.get("fights", [])  # the ones before it, one short record each
        self.picks: list[dict] = d.get("picks", [])
        self.choices: list[dict] = d.get("choices", [])  # events, relics and purchases
        self.boss: list = d.get("boss", [0, ""])  # the act it was looked up in, and the name of its boss
        self._back: int | None = None  # a turn number lower than the last one, seen once (not saved)

    def to_json(self) -> dict:
        return {"fight": self.fight, "fights": self.fights, "picks": self.picks, "choices": self.choices, "boss": self.boss}

    # ---------- writing
    def _place(self, floor: int, c) -> str:
        """Where this look at a fight belongs: "same" fight, "new" fight, the same fight "again" from its first
        turn (the saved run was loaded), or "misread"."""
        f = self.fight
        if not f:
            return "new"
        shared = bool({e.max_hp for e in c.enemies} & set(f["max_hps"]))
        last = f["turns"][-1]["turn"]
        if c.turn >= last:
            if f["over"]:
                return "same" if floor == f["floor"] and shared else "new"
            return "same" if floor == f["floor"] or shared else "new"
        if not shared or floor != f["floor"]:
            return "new"
        if c.turn == 1 and (last < 9 or c.hp == f["turns"][0]["hp"]):  # 10 and up can be read as 1
            return "again"
        return "misread"

    def see_fight(self, c, names: list[str], floor: int, kind: str) -> None:
        """One look at a fight, before each decision (so several times per turn)."""
        if c.turn < 1 or not c.enemies:
            return
        place = self._place(floor, c)
        if place == "misread":
            if self._back != c.turn:
                self._back = c.turn
                return
            # Twice in a row: this turn number is right and the higher one was the misread.
            self.fight["turns"] = [t for t in self.fight["turns"] if t["turn"] < c.turn] or self.fight["turns"][:1]
            place = "same"
        self._back = None
        if place == "new" and self.fight:
            self.fights.append(self._record(self.fight))
        if place != "same":
            self.fight = {"floor": floor, "kind": kind, "names": [], "count": 0, "max_hps": [], "over": False, "turns": []}
        f = self.fight
        f["over"], f["floor"] = False, floor
        if kind != "normal":
            f["kind"] = kind
        alive = [(e, names[i] if i < len(names) and names[i] else "enemy") for i, e in enumerate(c.enemies) if e.hp > 0]
        f["max_hps"] = sorted(set(f["max_hps"]) | {e.max_hp for e in c.enemies})
        if len(alive) > f["count"]:
            f["count"], f["names"] = len(alive), [n for _, n in alive]
        turns = f["turns"]
        if not turns or c.turn > turns[-1]["turn"]:
            if turns and c.turn == turns[-1]["turn"] + 1:
                self._enemy_turn(turns[-1], c.hp)
            turns.append({"turn": c.turn, "hp": c.hp, "played": []})
        t = turns[-1]
        if t.get("ended"):
            return  # End Turn was clicked: HP going down now is the enemies' doing
        t.update(hp_last=c.hp, block=c.block, foes=sum(e.hp for e, _ in alive),
                 attacks=[[n, e.incoming] for e, n in alive if e.incoming])

    @staticmethod
    def _enemy_turn(t: dict, hp: int) -> None:
        """The enemies acted: what it cost, and whether their attacks were read right."""
        t["lost"] = max(0, t["hp_last"] - hp)
        shown = sum(a for _, a in t["attacks"])
        if abs(max(0, shown - t["block"]) - t["lost"]) > 2:
            t["attacks"] = []

    def played(self, turn: int, what: str) -> None:
        """A card or potion the game took."""
        t = self.fight["turns"][-1] if self.fight and self.fight["turns"] else None
        if t and t["turn"] == turn:
            t["played"].append(what)

    def turn_ended(self, turn: int) -> None:
        t = self.fight["turns"][-1] if self.fight and self.fight["turns"] else None
        if t and t["turn"] == turn:
            t["ended"] = True

    def end_fight(self, hp: int) -> str:
        """The fight is over; hp may already include healing after it. Returns its one-line summary."""
        f = self.fight
        if not f or f["over"]:
            return ""
        f["over"] = True
        t = f["turns"][-1]
        if 0 <= hp < t["hp_last"]:
            t["lost"] = t["hp_last"] - hp
        return self._line(self._record(f))

    def pick(self, floor: int, took: str | None, offered: list[str], why: str = "") -> None:
        rec = {"floor": floor, "took": took, "over": [n for n in offered if n != took], "why": _short(why, 70)}
        if not self.picks or self.picks[-1] != rec:  # the click missed and the screen came back
            self.picks.append(rec)

    def choice(self, floor: int, what: str) -> None:
        rec = {"floor": floor, "what": _short(what, 110)}
        if rec not in self.choices[-3:]:
            self.choices.append(rec)

    # ---------- reading
    @staticmethod
    def _record(f: dict) -> dict:
        turns = f["turns"]
        worst = max(turns, key=lambda t: t.get("lost", 0))
        return {"floor": f["floor"], "kind": f["kind"], "names": f["names"], "turns": turns[-1]["turn"],
                "lost": max(0, turns[0]["hp"] - (turns[-1]["hp_last"] - turns[-1].get("lost", 0))),
                "worst": [worst["turn"], worst.get("lost", 0)]}

    @staticmethod
    def _line(r: dict) -> str:
        kind = f" ({r['kind']})" if r["kind"] != "normal" else ""
        line = f"Floor {r['floor']}, {_group(r['names'])}{kind}: lost {r['lost']} HP in {_turns(r['turns'])}"
        turn, lost = r["worst"]
        return line + (f", {lost} of it on turn {turn}" if lost and r["turns"] > 1 else "")

    def finished(self) -> list[dict]:
        return self.fights + ([self._record(self.fight)] if self.fight and self.fight["over"] else [])

    def _totals(self, done: list[dict]) -> str:
        line = f"{len(done)} fight{'' if len(done) == 1 else 's'} so far cost {sum(r['lost'] for r in done)} HP"
        parts = []
        normal = [r for r in done if r["kind"] == "normal"]
        for what, rs in (("against one enemy", [r for r in normal if len(r["names"]) < 2]),
                         ("against groups", [r for r in normal if len(r["names"]) > 1]),
                         ("elites", [r for r in done if r["kind"] == "elite"])):
            if rs:
                parts.append(f"{what} {round(sum(r['lost'] for r in rs) / len(rs))} each ({len(rs)})")
        return line + (": " + ", ".join(parts) if len(done) > 1 and len(parts) > 1 else "") + "."

    def fight_lines(self) -> list[str]:
        """For a question in a fight: this fight's earlier turns, what was played this turn, and what the run's
        earlier fights say about these enemies."""
        f = self.fight
        if not f or f["over"]:
            return []
        now, before = f["turns"][-1], f["turns"][:-1]
        lines = []
        if now["played"]:
            lines.append(f"- This turn you already played: {', '.join(now['played'])}.")
        for t, after in reversed(list(zip(before, f["turns"][1:]))[-TURNS_SHOWN:]):
            parts = ["played " + (", ".join(t["played"]) or "nothing")]
            if t.get("attacks"):
                parts.append("then attacked: " + ", ".join(f"{n} for {a}" for n, a in t["attacks"]))
            if "lost" in t:
                parts.append(f"lost {t['lost']} HP in the enemy turn")
            lines.append(f"- Turn {t['turn']}: " + "; ".join(parts) + ".")
        if before:
            lines.append(f"- This fight has cost {max(0, f['turns'][0]['hp'] - now['hp_last'])} HP so far.")
        met = [r for r in self.fights if set(r["names"]) & set(f["names"]) - {"enemy"}]
        lines += [f"- Met before: {self._line(r)}." for r in reversed(met[-2:])]
        if self.fights:
            lines.append("- This run: " + self._totals(self.fights))
        return _capped("Notes from this fight and run (facts for this plan; the numbers above are the current ones):", lines, FIGHT_CHARS)

    def run_lines(self) -> list[str]:
        """For every other question: how the fights went, and the last picks and choices."""
        done = self.finished()
        lines = []
        if done:
            lines.append("- " + self._totals(done))
            recent = done[-FIGHTS_SHOWN:]
            worst = max(done, key=lambda r: r["lost"])
            if worst not in recent and worst["lost"]:
                lines.append(f"- Costliest: {self._line(worst)}.")
            lines += [f"- {self._line(r)}." for r in reversed(recent)]
        for p in reversed(self.picks[-PICKS_SHOWN:]):
            over = ", ".join(p["over"])
            what = f"took {p['took']} over {over}" if p["took"] and over else f"took {p['took']}" if p["took"] else f"skipped {over}"
            lines.append(f"- Floor {p['floor']} cards: {what}" + (f" ({p['why']})" if p["why"] else "") + ".")
        lines += [f"- Floor {x['floor']}: {x['what']}." for x in reversed(self.choices[-CHOICES_SHOWN:])]
        boss = cx.boss_note(self.boss[1]) if self.boss[1] and ideas.on("boss") else ""
        return (["", boss] if boss else []) + _capped(
            "Notes from this run, newest first (what costs HP is what the deck lacks):", lines, RUN_CHARS)
