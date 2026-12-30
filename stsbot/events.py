"""Choices with written options (Neow at the start of a run, and events): read each option and score it.

Upgrades, removals, relics, gold, max HP and healing count for an option; curses and losing HP, max HP or
gold count against it. Options the bot cannot judge score about zero, so a clearly good one wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .ocr import Line
from .screen import join_text

CURSES = ["Curse", "Greed", "Ascender's Bane", "Doubt", "Regret", "Shame", "Pain", "Parasite", "Injury", "Clumsy",
          "Decay", "Normality", "Writhe", "Guilty", "Debt", "Poor Sleep", "Bad Luck", "Spore Mind", "Folly", "Enthralled",
          "Curse of the Bell"]
# "Receive Greed.": a named curse, not "Receive a random Curse". Groups: how many (or None), its name.
CURSE_GIVEN = re.compile(r"\b(?:Receive|Obtain|Gain)\s+(?:an?\s+|(\d)\s+)?(" + "|".join(CURSES[1:]) + r")\b")

QUESTS = ("Spoils Map", "Lantern Key", "Byrdonis Egg", "Dowsing")  # cards that cannot be played and pay out later
CARD_GIVEN = re.compile(r"\b(?:Receive|Obtain|Gain|Add)\s+(?:an?\s+|the\s+|(\d)\s+)?(" + "|".join(QUESTS) + r")\b")

# What an option does not say, by words of the event's title (slaythespire.wiki.gg, December 2026). Only what the option
# boxes leave out or say too late; prices and rewards are read on screen.
HIDDEN = {
    "punch off": "Fighting means TWO Punch Constructs at once (about 55 HP each). Stealing the relic adds a curse.",
    "dense vegetation": "Resting starts a fight with a group of Wrigglers right after the healing.",
    "tea party": "Drinking the tea heals fully but leaves a harmful relic for the rest of the run. The other way is a fight.",
    "battleworn dummy": "The dummy must be killed within 3 turns, or there is no reward: choose the strongest one that this deck "
                        "can surely kill in that time.",
    "lantern key": "Keeping the key means a fight against a heavily armored knight.",
    "tablet of truth": "Each deciphering costs Max HP, more every time, and there is no way back once begun.",
    "abyssal baths": "Bathing can be repeated, and each time costs more HP. Leave while HP is still high.",
    "slippery bridge": "Holding on can be repeated: it costs more HP each time and only changes which card is lost.",
    "colossal flower": "Each step deeper costs more HP than the last one.",
    "unrest site": "Resting heals fully and adds the curse Poor Sleep.",
    "wellspring": "Bathing removes a card and adds Guilty, a curse that leaves by itself after 5 fights.",
}


def hidden(title: str) -> str:
    """What is known about an event beyond its option boxes, "" if nothing."""
    words = re.sub(r"[^a-z ]", "", title.lower())
    return next((note for k, note in HIDDEN.items() if k in words), "")


def spaced(text: str) -> str:
    """The spaces that the reader loses before names and at numbers: "ReceiveGreed", "Add 1Dowsing", "drops2Relics"."""
    text = re.sub(r"(?<=[a-z\d])(?=[A-Z])|(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[a-z])(?!st\b|nd\b|rd\b|th\b|x\b)", " ", text)
    return re.sub(r"\b(Curse)(?=to\b)", r"\1 ", text)


def curses_in(text: str) -> list[str]:
    """The curses named in an option."""
    return [c for c in CURSES[1:] if re.search(rf"\b{re.escape(c)}\b", text)]


@dataclass
class Option:
    title: str
    text: str
    x: float  # where to click (the title), fractions of the window
    y: float


def option_hp_cost(text: str) -> int:
    """The HP an option costs at once (0: none, or not said)."""
    m = re.search(r"\bLose\s*(\d+)\s*HP|\bTake\s*(\d+)\s*damage", text, re.I)
    return int(m.group(1) or m.group(2)) if m else 0


def gives_up(text: str, deck_names) -> list[str]:
    """The cards of the deck, other than Strikes, Defends and curses, that an option names as taken away. In run H
    (2026-12-29) Inflame+, the only lasting Strength, went that way because a removal counted as a gain."""
    out = []
    for n in dict.fromkeys(deck_names):
        base = n.rstrip("+")
        if base not in ("Strike", "Defend", *CURSES) and re.search(
                rf"\b(?:Remove|Lose|Give up|Give|Trade|Sacrifice|Transform)\b[^.]*(?<!\w){re.escape(base)}(?!\w)|"
                rf"(?<!\w){re.escape(base)}\+?\s+is\s+(?:removed|lost|taken|transformed)\b", text, re.I):
            out.append(n)
    return out


def option_value(text: str, hp: int, max_hp: int) -> tuple[float, list[str]]:
    v, why = 0.0, []

    def num(pat):
        m = re.search(pat, text, re.I)
        return int(m.group(1)) if m else 0

    if re.search(r"\bUpgrade", text):
        v += 3.0; why.append("upgrade")
    if re.search(r"\bRemove", text):
        v += 4.0; why.append("card removal")
    relics = re.search(r"(\d+)\s*(random\s*)?relics\b", text, re.I)
    if relics:
        v += 4.0 * int(relics.group(1)); why.append(f"{relics.group(1)} relics")
    elif re.search(r"\brelic\b", text, re.I):
        v += 4.0; why.append("relic")
    if re.search(r"\badditional\s+(Strike|Defend)", text, re.I):
        v -= 1.0; why.append("extra basic cards")
    if re.search(r"\bTransform", text):
        v += 1.5; why.append("transform")
    if re.search(r"Choose\s*\d+\s*of|card reward|add .*cards? to your Deck", text, re.I):
        v += 2.0; why.append("card choice")
    if re.search(r"\bpotion", text, re.I):
        v += 1.0; why.append("potion")
    gold = num(r"Gain\s*(\d+)\s*Gold")
    if gold:
        v += gold / 45; why.append(f"+{gold} gold")
    mhp = num(r"Gain\s*(\d+)\s*Max HP") or num(r"Max HP by\s*(\d+)")
    if mhp:
        v += mhp / 2.5; why.append(f"+{mhp} max HP")
    heal = num(r"Heal\s*(\d+)")
    if heal:
        v += min(heal, max_hp - hp) / 5; why.append(f"heal {heal}")
    lose_hp = option_hp_cost(text)
    if lose_hp and not re.search(r"Lose\s*\d+\s*Max HP", text):
        v -= lose_hp / (3 if hp < 0.5 * max_hp else 5); why.append(f"-{lose_hp} HP")
    lose_mhp = num(r"Lose\s*(\d+)\s*Max HP")
    if lose_mhp:
        v -= lose_mhp / 1.5; why.append(f"-{lose_mhp} max HP")
    lose_gold = num(r"(?:Lose|Pay)\s*(\d+)\s*Gold")
    if lose_gold:
        v -= lose_gold / 45; why.append(f"-{lose_gold} gold")
    if any(re.search(rf"\b{re.escape(c)}\b", text) for c in CURSES):
        v -= 6.0; why.append("curse")
    if re.search(r"\b(Receive|Obtain) the\b", text) and not any(c in text for c in CURSES):
        v += 1.5; why.append("free item")
    if re.search(r"ignore\s*paths", text, re.I):
        v += 1.0; why.append("route freedom")
    return round(v, 2), why


def read_options(lines: list[Line], W: int, H: int, region=(0.24, 0.8, 0.6, 0.97),
                 bare: bool = False) -> list[Option]:
    """Options laid out as a title line with its description under it, top to bottom. bare: also those that have only a
    title (the way out of some events), which can be other text on the screen as well."""
    x0, x1, y0, y1 = region
    inside = [l for l in lines if x0 < l.center[0] / W < x1 and y0 < l.center[1] / H < y1
              and l.text.strip().lower() != "proceed"]
    inside.sort(key=lambda l: l.center[1])
    groups: list[list[Line]] = []
    for l in inside:
        if groups and l.center[1] - groups[-1][-1].center[1] < 0.035 * H:
            groups[-1].append(l)
        else:
            groups.append([l])
    out = []
    for g in groups:
        rows = sorted(g, key=lambda l: (l.center[1], l.box[0]))
        title = rows[0]
        rest = [l for l in rows[1:] if abs(l.center[1] - title.center[1]) > 0.01 * H]
        same_row = [l for l in rows[1:] if abs(l.center[1] - title.center[1]) <= 0.01 * H]
        title_text = " ".join(l.text for l in sorted([title] + same_row, key=lambda l: l.box[0]))
        out.append(Option(title_text, spaced(join_text(rest, H)), title.center[0] / W, title.center[1] / H))
    return [o for o in out if o.text or bare and re.search(r"[A-Za-z]{3}", o.title)]


def best_option(options: list[Option], hp: int, max_hp: int,
                deck_names=(), rules=()) -> tuple[int | None, list[tuple[float, list[str]]]]:
    """rules: the learned rules; one that says never to take a curse weighs more than the gold that comes with it."""
    vals = [option_value(f"{o.title} {o.text}", hp, max_hp) for o in options]
    for i, o in enumerate(options):
        if never := [c for c in curses_in(o.text) if any(re.search(rf"\b(?:never|avoid|refuse|do not|don't)\b[^.]*\b{re.escape(c)}\b", r, re.I)
                                                         for r in rules)]:
            vals[i] = round(vals[i][0] - 9.0, 2), vals[i][1] + ["a learned rule says never " + ", ".join(never)]
    for i, o in enumerate(options):
        if lost := gives_up(o.text, deck_names):
            vals[i] = round(vals[i][0] - 9.0 * len(lost), 2), vals[i][1] + ["gives up " + ", ".join(lost)]
    if not vals:
        return None, []
    return max(range(len(vals)), key=lambda i: vals[i][0]), vals
