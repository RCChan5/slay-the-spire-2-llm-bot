"""Card effects from card text (as read off the card by OCR).

The hovered card shows its live text (Strength and upgrades already counted), so effects are parsed from
what is on screen each turn. Starter cards are known in advance in case a hover read fails.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

KNOWN_TEXT = {
    "Strike": ("Attack", "Deal 6 damage."),
    "Defend": ("Skill", "Gain 5 Block."),
    "Bloodletting": ("Skill", "Lose 3 HP. Gain 2 Energy."),  # its energy icons are not read as text
    "Bash": ("Attack", "Deal 8 damage. Apply 2 Vulnerable."),
}


@dataclass
class Effects:
    kind: str = ""  # Attack, Skill, Power, Curse, Status, or "" if unknown
    end_hurt: int = 0  # "At the end of your turn, if this is in your Hand, take N damage" (block soaks it)
    end_loss: int = 0  # "... lose N HP" (Beckon: block does not help)
    self_loss: int = 0  # "Lose N HP" when played (Bloodletting; block does not help)
    loss_per_card: int = 0  # "... lose N HP for each card in your Hand" (Regret)
    condition: str = ""  # "Can only be played if ..." (Pact's End, Clash, Grand Finale)
    damage: int = 0
    hits: int = 1
    all_enemies: bool = False
    block: int = 0
    vulnerable: int = 0
    weak: int = 0
    strength: int = 0
    enemy_strength: int = 0
    draw: int = 0
    energy: int = 0
    exhaust: bool = False
    upgrades_hand: bool = False  # "Upgrade a card in your Hand" (Armaments)
    clears_hand: int = 0  # how many cards from the hand it discards or exhausts ("Exhaust 1 card", ...)
    cheaper: int = 0  # "Costs N less for each Attack played this turn" (Stomp)
    exhausts_hand: str = ""  # "other": every card in hand but Attacks is exhausted (Second Wind); "all" (Fiend Fire, Stoke)
    per_exhausted: bool = False  # its block, hits or draws count once for each of them
    spent_block: int = 0  # more block and energy if a card was exhausted this turn (Evil Eye, Forgotten Ritual)
    spent_energy: int = 0
    attack_energy: int = 0  # energy for each Attack in hand (Expect a Fight)
    left_energy: int = 0  # energy when it is itself exhausted (Drum of Battle)
    needs_ashes: int = 0  # it does nothing with fewer cards than this in the exhaust pile (Pact's End)
    hurt_hits: int = 0  # how often it hits if HP was lost this turn (Spite)
    strength_block: int = 0  # more block for each Strength the player has (Expect a Fight)
    shelter: bool = False  # Vulnerable enemies deal half damage this turn (Colossus)
    reflect: int = 0  # damage to the attacker for each of its hits this turn (Flame Barrier)
    next_free: bool = False  # the next Attack costs nothing (Unrelenting)
    next_twice: int = 0  # so many Attacks after it are played twice (One-Two Punch)
    bomb: int = 0  # damage to all enemies in three turns (The Bomb)
    heal: int = 0  # HP (Not Yet)
    rage: int = 0  # block for each Attack played after it this turn (Rage)
    twice_vulnerable: bool = False  # hits twice if the enemy is Vulnerable (Dismantle)
    replay: int = 0  # how often it is played again at once ("Replay 1."): all it does happens once more
    saps: int = 0  # Strength the enemies hit lose until the end of the turn (Mangle, Shackling Potion)
    escape: int = 0  # turns it adds to the Sandpit (Frantic Escape); each play makes this copy cost 1 more
    slam: bool = False  # deals as much damage as the player has block (Body Slam)
    doubles_block: bool = False  # Entrench
    vuln_strength: int = 0  # Strength for each Vulnerable on the enemy it is aimed at (Dominate)
    vuln_damage: int = 0  # more damage for each Vulnerable on the enemy (Bully)
    unplayable: bool = False
    known: bool = False  # text was read and at least one effect understood
    text: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def plays(self) -> int:
        return 1 + self.replay

    @property
    def needs_target(self) -> bool:
        return (self.damage > 0 or self.slam or self.vulnerable > 0 or self.weak > 0 or self.saps > 0 or self.vuln_strength > 0) and not self.all_enemies


def _num(pattern: str, text: str) -> int:
    m = re.search(pattern, text, re.I)
    return int(m.group(1)) if m else 0


def _debuff(n: int) -> int:
    """Debuff stacks on cards are small; OCR sometimes doubles a digit ("Apply 11 Vulnerable" for 1)."""
    if n > 6:
        s = str(n)
        return int(s[0]) if len(set(s)) == 1 else min(n, 6)
    return n


def clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    # Common OCR slips on the game's serif font.
    text = re.sub(r"\bIdamage\b", "damage", text)
    return text.replace("Biock", "Block").replace("BIock", "Block").replace("darnage", "damage")


def parse(text: str, kind: str = "") -> Effects:
    t = clean(text)
    e = Effects(kind=kind, text=t)
    if kind == "Power":  # what it does on later turns or on a trigger does not happen when it is played
        t = re.sub(r"(At the (start|end) of (your|each) turn|Whenever|The first time)\b[^.]*\.?|"
                   r"[^.]*at the start of (each|your) turn\.?", "", t, flags=re.I)
    else:  # sentences that act only later or under a condition are read on their own
        m = re.search(r"Exhaust (all non-?\s?Attack cards in )?your Hand|Exhaust all non-?\s?Attack", t, re.I)
        if m:
            e.exhausts_hand = "other" if "non" in m.group(0).lower() else "all"
            e.per_exhausted = bool(re.search(r"for each (card )?Exhausted|for each card", t, re.I))
        ritual = r"[^.]*\bif you(?: have)? Exhausted a card this turn[^.]*\.?"
        for part in re.findall(ritual, t, re.I):
            e.spent_block += _num(r"gain (?:another )?(\d+) Block", part)
            e.spent_energy += _num(r"gain (\d+) Energy", part)
        e.left_energy = _num(r"When this card is Exhausted, gain (\d+) Energy", t)
        e.needs_ashes = _num(r"If you have (\d+) or more cards in your Exhaust Pile", t)
        e.hurt_hits = _num(r"If you lost HP this turn, hits (\d+) times", t)
        e.strength_block = _num(r"Gains? (\d+) additional Block for each Strength", t)
        e.attack_energy = _num(r"Gain\s*(\d+)\s*Energy for each Attack in your Hand", t)
        e.rage = _num(r"Whenever you play an Attack this turn, gain (\d+) Block", t)
        e.twice_vulnerable = bool(re.search(r"If the enemy is Vulnerable, hits twice", t, re.I))
        t = re.sub(ritual + r"|When this card is Exhausted[^.]*\.?|Whenever you (?:are attacked|play an Attack|gain Block) this turn[^.]*\.?|"
                   r"If you lost HP this turn[^.]*\.?|Gain\s*\d+\s*Energy for each Attack in your Hand\.?", "", t, flags=re.I)
    e.damage = _num(r"Deal\s*(\d+)\s*damage", t)
    e.hits = _num(r"(\d+)\s*times", t) or (2 if re.search(r"damage twice", t, re.I) else 1)
    e.all_enemies = bool(re.search(r"ALL (?:players and )?enem", t, re.I))
    e.block = _num(r"Gain\s*(\d+)\s*Block", t)
    e.slam = bool(re.search(r"damage equal to your (?:current )?Block", t, re.I))
    e.doubles_block = bool(re.search(r"\bDouble your (?:current )?Block", t, re.I))
    e.vulnerable = _debuff(_num(r"Apply\s*(\d+)\s*Vulnerable", t))
    e.weak = _debuff(_num(r"Apply\s*(\d+)\s*Weak", t))
    e.vuln_strength = _num(r"Gain\s*(\d+)\s*Strength for each Vulnerable", t)
    e.vuln_damage = _num(r"(\d+)\s*additional damage for each Vulnerable", t)
    e.strength = 0 if e.vuln_strength else _num(r"Gain\s*(\d+)\s*Strength", t)
    e.enemy_strength = _num(r"enem\w* gains?\s*(\d+)\s*Strength", t)
    if m := re.search(r"Apply\s*(\d+)\s*(?:Weak and Vulnerable|Vulnerable and Weak)", t, re.I):  # Shockwave
        e.weak = e.vulnerable = _debuff(int(m.group(1)))
    e.saps = _num(r"enem\w* loses?\s*(\d+)\s*Strength this turn", t)
    e.draw = _num(r"Draw\s*(\d+)\s*card", t) or (1 if re.search(r"Draw a card", t, re.I) else 0)
    if re.search(r"Add 1 random (?:Upgraded )?card into your Hand for each card Exhausted", t, re.I):  # Stoke
        e.draw = 1
    e.energy = _num(r"Gain\s*(\d+)\s*Energy", t)
    if re.search(r"Add a random Attack into your Hand|Play the top card of your Draw Pile", t, re.I):  # Infernal Blade, Havoc
        e.draw = 1
    e.shelter = bool(re.search(r"50% less damage from Vulnerable enemies", t, re.I))
    e.reflect = _num(r"Whenever you are attacked this turn, deal (\d+) damage back", e.text)
    e.next_free = bool(re.search(r"next Attack you play costs 0", t, re.I))
    if m := re.search(r"your next (?:(\d+) )?Attacks? (?:is|are) played an extra time", t, re.I):
        e.next_twice = int(m.group(1) or 1)
    e.bomb = _num(r"At the end of \d turns, deal (\d+) damage to ALL", t)
    e.damage = 0 if e.bomb else e.damage
    e.heal = _num(r"(?:^|\.\s*)Heal\s*(\d+)\s*HP", t)
    e.exhaust = bool(re.search(r"\bExhaust\.", t))
    e.upgrades_hand = bool(re.search(r"Upgrade\s*(a|\d+|ALL)\s*cards?\s*in\s*your\s*Hand", t, re.I))
    m = re.search(r"(Exhaust|Discard)\s*(a|\d+)\s*(random\s*)?cards?", t, re.I)
    e.clears_hand = (1 if m.group(2).lower() == "a" else int(m.group(2))) if m else 0
    m = re.search(r"Costs?\s*(\d+)?\D{0,12}?less.{0,25}?each Attack played this turn", t, re.I)
    e.cheaper = int(m.group(1) or 1) if m else 0
    e.end_hurt = _num(r"end of your turn.{0,40}?take\s*(\d+)\s*damage", t)
    m = re.search(r"end of your turn.{0,40}?lose\s*(\d+)\s*HP(\s*for each card)?", t, re.I)
    if m:
        if m.group(2):
            e.loss_per_card = int(m.group(1))
        else:
            e.end_loss = int(m.group(1))
    e.self_loss = _num(r"(?:^|\.\s*)Lose\s*(\d+)\s*HP", t)
    if kind == "Potion" and re.search(r"damage to ALL players", t, re.I):  # Foul Potion
        e.self_loss = e.damage
    m = re.search(r"Can only be played if ([^.]+)\.", t, re.I)
    e.condition = m.group(1).strip() if m else ""
    e.unplayable = bool(re.search(r"Unplayable", t, re.I)) or kind in ("Curse", "Status", "Quest")
    e.escape = _num(r"Increase\s*(?:the\s*)?Sandpit\s*by\s*(\d+)", t)
    if e.escape:  # a Status card that has to be played
        e.unplayable = False
    e.known = e.unplayable or any((e.slam, e.vuln_strength, e.doubles_block, e.escape, e.saps, e.damage, e.block, e.vulnerable, e.weak, e.strength, e.draw, e.energy,
                                   e.upgrades_hand, e.clears_hand, e.exhausts_hand, e.spent_block,
                                   e.spent_energy, e.attack_energy, e.rage, e.shelter, e.reflect, e.next_twice,
                                   e.bomb, e.heal))
    m = re.search(r"(?:^|\.\s*)Replay\s*(\d*)\s*(?:\.|$)", t, re.I)  # not "gains Replay 2": that is another card
    if m and not e.per_exhausted:  # (played again, such a card finds nothing left to exhaust)
        e.replay = min(int(m.group(1) or 1), 9)
        for what in ("self_loss", "energy", "spent_energy", "attack_energy", "draw", "strength", "vuln_strength", "enemy_strength", "rage"):
            setattr(e, what, getattr(e, what) * e.plays)  # damage, block and debuffs are counted play by play
    if kind == "Power":
        e.known = True  # powers are valued as a whole by the planner
    return e


def effects_for(name: str, text: str, kind: str, known_text: dict[str, tuple[str, str]] | None = None) -> Effects:
    """Effects from the read text. When the read gave nothing usable, the text saved when the card was
    picked (known_text: name -> (kind, text)) is used, then the starter list."""
    e = parse(text, kind)
    if e.known:
        return e
    if known_text and name in known_text:
        k, t = known_text[name]
        saved = parse(t, k)
        if saved.known:
            saved.notes.append("text from the tracked deck")
            return saved
    base = name.rstrip("+")
    if base in KNOWN_TEXT:
        k, t = KNOWN_TEXT[base]
        e = parse(t, k)
        e.notes.append("starter text used")
    return e


def is_minus(n: int, cards: list[tuple[int, int]], share: float = 1.0) -> bool | None:
    """Is a Strength or Dexterity read as n really -n? The minus of its small number is not read, but the cards show
    what it does. cards: (number on the card now, number without it); share: 0.75 with Weak or Frail. None: unclear."""
    votes = 0
    for now, base in cards:
        plus, minus = abs(now - int((base + n) * share)), abs(now - int(max(0, base - n) * share))
        votes += (minus < plus) - (plus < minus)
    return None if votes == 0 else votes > 0


def doubled_digit(n: int, cards: list[tuple[int, int]]) -> int:
    """Strength read as 13 when every attack shows +3: a digit too many. cards: as in is_minus, without Weak. Returns
    the Strength the cards show, or n."""
    shown = {now - base for now, base in cards}
    s = shown.pop() if len(shown) == 1 else 0
    return s if n > 9 and 0 < s < n and str(n).endswith(str(s)) else n


def fill_from_known(e: Effects, known_text: str, kind: str = "") -> Effects:
    """Fill what the screen read missed from the card list's text: end-of-turn damage or HP loss (Infection,
    Burn, Beckon, Regret) and play conditions. The hovered text once came out with its words out of order."""
    if not known_text:
        return e
    k = parse(known_text, kind)
    if k.known and not e.known:  # nothing of the read text was understood ("Gain Exhaust." for Forgotten Ritual)
        k.exhaust |= e.exhaust
        k.notes = [*e.notes, "text from the card file"]
        e.__dict__.update(k.__dict__)
        return e
    for f in ("end_hurt", "end_loss", "loss_per_card", "cheaper"):
        if not getattr(e, f) and getattr(k, f):
            setattr(e, f, getattr(k, f))
    if not e.condition and k.condition:
        e.condition = k.condition
    if k.escape and not e.escape:
        e.escape, e.unplayable, e.known = k.escape, False, True
    return e
