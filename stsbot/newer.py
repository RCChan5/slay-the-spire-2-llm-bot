"""What the game changed after the monster file in context/ was made, for act 3's bosses and elites (slaythespire.wiki.gg,
December 2026, version 0.111.1). context.py puts it over the file when that is loaded."""

from __future__ import annotations

import copy

GONE = {"Door", "Doormaker"}  # replaced by Aeonglass; the file still has them as bosses

POWERS = {
    "Withering Presence": "Every 6 cards you play, a Wither is added to your Hand.",
    "Bound": "Only 1 Bound card can be played each turn.",
}


def _hit(id: str, name: str, damage: int, asc: int, hits: int | None = None, effects=(), **more) -> dict:
    return {"id": id, "name": name, "intents": ["MultiAttack" if hits else "SingleAttack"], "damage": damage, "damage_asc": asc,
            "asc_level": 9, "hits": hits, "effects": list(effects),
            "text": f"Deals {damage} ({asc} at Asc 9+) damage" + (f" {hits} times." if hits else "."), **more}


def _power(power: str, amount: int, asc: int | None = None, target: str = "self", **more) -> dict:
    return {"type": "apply_power", "power": power, "amount": amount, "amount_asc": asc, "asc_level": 9 if asc else None,
            "target": target, **more}


def _cards(card: str, count: int, asc: int | None, pile: str) -> dict:
    return {"type": "add_card", "card": card, "count": count, "count_asc": asc, "asc_level": 9 if asc else None, "pile": pile,
            "target": "player"}


def _circle(*ids: str) -> dict:
    return {i: {"type": "move", "next": ids[(k + 1) % len(ids)]} for k, i in enumerate(ids)}


AEONGLASS = {
    "id": "aeonglass", "name": "Aeonglass", "type": "boss", "acts": ["Act 3 - Glory"],
    "hp": {"min": 512, "max": 512, "asc_min": 535, "asc_max": 535, "asc_level": 8},
    "starting_powers": [{"power": "Withering Presence", "amount": 1}],  # its Artifact is read on screen: the page has no number
    "pattern": ["Ebb \u2192 Eye Lasers \u2192 Increasing Intensity \u2192 repeats from Ebb"],
    "moves": [
        _hit("EBB_MOVE", "Ebb", 22, 26, effects=[{"type": "gain_block", "amount": 33, "target": "self"}]),
        _hit("EYE_LASERS_MOVE", "Eye Lasers", 11, 12, 2),
        {"id": "INCREASING_INTENSITY_MOVE", "name": "Increasing Intensity", "intents": ["Buff", "Status"], "damage": None,
         "hits": None, "effects": [_cards("Wither", 1, 2, "Discard"), _power("Strength", 3, 4, grows=True)],
         "text": "Adds Wither to your Discard Pile, makes all Withers hurt more and gains Strength, more each time."}],
    "state_machine": {"initial": "EBB_MOVE", "states": _circle("EBB_MOVE", "EYE_LASERS_MOVE", "INCREASING_INTENSITY_MOVE")},
}


def _amalgam(m: dict) -> None:
    for x in m["moves"]:
        new = {"TACKLE_1_MOVE": (26, 32), "TACKLE_2_MOVE": (18, 22), "TACKLE_3_MOVE": (14, 16), "TACKLE_4_MOVE": (14, 16)}.get(x["id"])
        if new:
            x["damage"], x["damage_asc"] = new
            x["text"] = f"Deals {new[0]} ({new[1]} at Asc 9+) damage."


def _queen(m: dict) -> None:
    for x in m["moves"]:
        if x["id"] == "BURN_BRIGHT_FOR_ME_MOVE":
            x["effects"] = [_power("Strength", 1, target="minion"), {"type": "gain_block", "amount": 20, "target": "self"}]
            x["text"] = "Gives the Torch Head Amalgam 1 Strength. Gains 20 Block. Repeats while the Amalgam lives."


def _subject(m: dict) -> None:
    """Three lives, each with its own moves: the most HP it has tells which one it is."""
    m["lives"] = {"100": (200, "MULTI_CLAW_MOVE"), "111": (212, "MULTI_CLAW_MOVE"),
                  "200": (300, "PHASE3_LACERATE_MOVE"), "212": (313, "PHASE3_LACERATE_MOVE")}
    for x in m["moves"]:
        if x["id"] == "MULTI_CLAW_MOVE":
            x.update(hits=3, grows=True, intents=["MultiAttack"], text="Deals 10 (11 at Asc 9+) damage 3 times, once more each turn.")
    m["state_machine"]["states"]["MULTI_CLAW_MOVE"] = {"type": "move", "next": "MULTI_CLAW_MOVE"}


def _mecha(m: dict) -> None:
    for x in m["moves"]:
        if x["id"] == "FLAMETHROWER_MOVE":
            x.update(damage=8, damage_asc=12, intents=["SingleAttack", "Status"],
                     text="Deals 8 (12 at Asc 9+) damage. Adds 4 Burn to your Hand.")


CHANGED = {"Torch Head Amalgam": _amalgam, "Queen": _queen, "Test Subject": _subject, "Mecha Knight": _mecha}


def update(monsters: list[dict]) -> list[dict]:
    """The file's monsters as they are now (the file's own entries stay as they are)."""
    if not monsters:
        return monsters
    out = []
    for m in monsters:
        if m["name"] in GONE:
            continue
        if m["name"] in CHANGED:
            m = copy.deepcopy(m)
            CHANGED[m["name"]](m)
        out.append(m)
    return out + ([] if any(m["name"] == AEONGLASS["name"] for m in out) else [AEONGLASS])


# Without it "Wither" is taken for the curse Writhe
WITHER = {"id": "wither", "name": "Wither", "character": "status", "type": "status", "rarity": "status", "cost": None,
          "cost_upgraded": None, "text": "At the end of your turn, if this is in your Hand, take 3 damage.",
          "text_upgraded": "At the end of your turn, if this is in your Hand, take 6 damage.", "keywords": ["unplayable"],
          "keywords_upgraded": ["unplayable"], "tags": [], "notes": ""}


# As read on a reward in the installed game (0.111.1), where the card file has "Gain 3 Energy." without the condition
SEEN = {"Forgotten Ritual": {"text": "If you Exhausted a card this turn, gain 3 Energy.",
                             "text_upgraded": "If you Exhausted a card this turn, gain 4 Energy."}}


def add_cards(cards: list[dict]) -> list[dict]:
    """The card file with the cards it lacks, and with the texts seen in the game where it differs."""
    cards = [{**c, **SEEN[c["name"]]} if c["name"] in SEEN else c for c in cards]
    return cards + [WITHER] if cards and all(c["name"] != WITHER["name"] for c in cards) else cards


def life(m: dict | None, max_hp: int) -> tuple[int, str | None]:
    """(how many lives come after this one, the move this one begins with) for an enemy that revives with more HP."""
    lives = (m or {}).get("lives") or {}
    n, k = 0, str(max_hp)
    while k in lives:
        n, k = n + 1, str(lives[k][0])
    return n, next((move for hp, move in lives.values() if hp == max_hp), None)
