"""Shops: what to buy with the gold in hand, by rules (brain.decide_shop asks the LLM and falls back to these).

Each thing for sale gets a gain on the draft value scale (draft.py: a basic card is about 3, a key card of
the committed build 10 or more):
- cards: how far the card's value is above the bar a card reward must beat; once a build is committed, only
  cards of that build (the user's guide in context/builds, and builds.py) or that fill a gap in the deck
  (AoE, block, draw) count;
- removal: the README's order (curses, Strike, Defend, the weakest card), one per shop; a Strike build keeps
  its Strikes (the user's build rules);
- relics: a flat gain (they work in every fight and never clog the deck), more when they fit the build;
- potions: potions.py's own value in a typical fight, more at low HP. One slot stays free.
Every 100 gold spent must bring at least 1 point. The set with the most gain that the gold covers is bought,
best first.

Nothing here reads the screen or clicks: shopread.py reads it and bot.py's shop_step buys.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import product

from . import context as cx
from .builds import BUILDS, _meets, roles
from .campfire import best_removal
from .cards import parse
from .draft import Deck, DeckCard, choose, deck_average, deck_needs, load_ratings, value
from .potions import Potion, potion_value

REMOVAL = "Card removal"
GOLD_PER_POINT = 100.0
RELIC_GAIN = 5.0
REMOVAL_GAIN = {"curse": 5.0, "Strike": 3.0, "Defend": 2.5}  # a curse counts more, as in route.py
BUILD_BONUS = {"key": 4.0, "support": 2.5, "keyword": 1.0}  # what builds.build_bonus gives in a committed build
# Cards with Eternal cannot be removed. Named here too for when context/ is missing.
ETERNAL = {"Ascender's Bane", "Curse of the Bell", "Folly", "Greed"}
LOW_HP = 0.5
FAKE_WORTH, FAKE_MOST, FAKE_KEEPS = 1.2, 2, 100  # the Fake Merchant: least gain, most relics bought, gold kept for a real shop


@dataclass
class ShopCard:
    name: str
    cost: int | None  # energy
    kind: str
    text: str
    price: int


@dataclass
class ShopItem:
    """A relic or a potion."""
    name: str
    text: str
    price: int


@dataclass
class Shop:
    cards: list[ShopCard] = field(default_factory=list)
    relics: list[ShopItem] = field(default_factory=list)
    potions: list[ShopItem] = field(default_factory=list)
    removal_price: int | None = None  # None: removal not offered (or already used)


@dataclass
class ShopRun:
    """What the decision needs to know about the run."""
    gold: int
    deck: Deck
    hp: int
    max_hp: int
    floor: int = 1
    build: str = "flexible"  # as in run.Run
    committed_at: int | None = None
    relics: list[str] = field(default_factory=list)
    potions_held: int = 0
    potion_slots: int = 3
    last: bool = False  # no shop is planned any more, and the run ends with this act

    @property
    def potion_room(self) -> int:
        """How many potions may be bought: one slot always stays free (the user's rule)."""
        if "Sozu" in self.relics:  # no more potions can be had with it
            return 0
        return max(0, self.potion_slots - 1 - self.potions_held)


@dataclass
class Purchase:
    kind: str  # "card", "relic", "potion" or "removal"
    index: int  # into the shop's list of that kind (0 for the removal)
    name: str
    price: int
    target: str = ""  # removal: the card to remove
    gain: float = 0.0
    why: str = ""


@dataclass
class ShopPlan:
    buys: list[Purchase]
    why: str


def build_id(build: str, committed_at: int | None) -> str | None:
    """The committed build's key in builds.BUILDS, from its name in the run ("Exhaust / infinite", or a file
    title such as "Self Damage"). None while flexible, or for a build only the user's guides know."""
    if not committed_at:
        return None
    n = "".join(ch for ch in build.lower() if ch.isalpha())
    words = {"exhaust": "exhaust", "selfdamage": "self_damage", "strength": "strength", "barricade": "block",
             "vulnerable": "vulnerable", "strike": "strike"}
    return next((bid for w, bid in words.items() if w in n), None)


def build_role(name: str, text: str, run: ShopRun) -> str | None:
    """The card's part in the committed build: "key", "support", "keyword" or None. The user's guide for the
    build comes first (its Key cards and Good cards), then builds.py."""
    if not run.committed_at:
        return None
    base = name.rstrip("+")
    if base in cx.build_cards(run.build, "Key cards"):
        return "key"
    role = roles(name, text).get(build_id(run.build, run.committed_at))
    if role != "key" and base in cx.build_cards(run.build, "Good cards"):
        return "support"
    return role


def removable(card: DeckCard, run: ShopRun) -> bool:
    known = cx.card(card.name) or {}
    if card.name in ETERNAL or "eternal" in card.text.lower() or "eternal" in (known.get("keywords") or []):
        return False
    return not (build_id(run.build, run.committed_at) == "strike" and "Strike" in card.name)


def removal_target(run: ShopRun) -> tuple[DeckCard | None, str]:
    cards = [c for c in run.deck.cards if removable(c, run)]
    i, scores = best_removal(cards, run.deck, run.floor)
    return (None, "") if i is None else (cards[i], scores[i][1])


def wares(shop: Shop, run: ShopRun) -> list[Purchase]:
    """Everything for sale, whatever it costs. Relics already owned are left out."""
    out = [Purchase("card", i, c.name, c.price) for i, c in enumerate(shop.cards)]
    out += [Purchase("relic", i, r.name, r.price) for i, r in enumerate(shop.relics) if r.name not in run.relics]
    out += [Purchase("potion", i, p.name, p.price) for i, p in enumerate(shop.potions)]
    target, why = removal_target(run) if shop.removal_price is not None else (None, "")
    if target is not None:
        out.append(Purchase("removal", 0, REMOVAL, shop.removal_price, target.name, why=why))
    return out


def _removal_gain(run: ShopRun, target: str) -> float:
    card = next(c for c in run.deck.cards if c.name == target)
    if card.kind == "Quest":
        return 0.0
    if card.kind in ("Curse", "Status") or parse(card.text, card.kind).unplayable:
        return REMOVAL_GAIN["curse"]
    base = card.name.rstrip("+")
    if base in REMOVAL_GAIN:
        return REMOVAL_GAIN[base]
    # No basics left: worth it only for a card well below the rest of the deck.
    ratings = load_ratings()
    v = value(card.name, card.cost, card.kind, card.text, run.deck, run.floor, ratings, in_deck=True)[0]
    return min(REMOVAL_GAIN["Defend"], deck_average(run.deck, run.floor, ratings) - v)


def _potion_gain(p: ShopItem, run: ShopRun) -> float:
    """The potion's value against two enemies attacking for 15, scaled down: it works once."""
    potion = Potion(0, 0.0, p.name, p.text, parse(p.text, "Potion"))
    v = 0.15 * potion_value(potion, 15, 0, run.hp, run.max_hp, 2, 40)
    return v * (1.5 if run.hp < LOW_HP * run.max_hp else 1.0)


def _score(shop: Shop, run: ShopRun, best_relic: str | None) -> list[Purchase]:
    bid = build_id(run.build, run.committed_at)
    ch = choose(shop.cards, run.deck, run.floor, committed=bid)
    needs = deck_needs(run.deck)
    out = wares(shop, run)
    for b in out:
        if b.kind == "card":
            c = shop.cards[b.index]
            v, why = ch.values[b.index]
            b.gain, b.why = v - ch.bar, "; ".join(why)
            role = build_role(c.name, c.text, run)
            # A card only the user's guide names for this build is worth as much as one builds.py names.
            extra = BUILD_BONUS.get(role, 0.0) - BUILD_BONUS.get(roles(c.name, c.text).get(bid), 0.0)
            if extra > 0:
                b.gain += extra
                b.why += f"; {role} card in the {run.build} guide"
            if run.committed_at and role is None and not any(_meets(n, c.text) for n in needs):
                b.gain, b.why = 0.0, f"off-build (deck is {run.build}) and fills no gap"
        elif b.kind == "relic":
            b.gain, b.why = RELIC_GAIN, "relic: works in every fight"
            if bid and bid in roles(b.name, shop.relics[b.index].text):
                b.gain += 2.0
                b.why += f"; fits {BUILDS[bid].name}"
            if b.name == best_relic:
                b.gain += 3.0  # more than a keyword match
                b.why += "; the relic that helps this deck most"
        elif b.kind == "potion":
            b.gain, b.why = _potion_gain(shop.potions[b.index], run), "potion for a hard fight"
        else:
            b.gain, b.why = _removal_gain(run, b.target), f"remove {b.target}: {b.why}"
    return out


def fake_gain(name: str, run: ShopRun) -> float:
    """What a relic of the Fake Merchant is worth on the same scale, where a real relic counts RELIC_GAIN. Estimates."""
    if name == "Strike Dummy???":  # 1 damage for each Strike played
        return 0.3 * sum("Strike" in c.name for c in run.deck.cards)
    if name == "Lee's Waffle???":  # heals 10%
        missing = run.max_hp - run.hp
        return 0.0 if missing < 0.1 * run.max_hp else 2.0 if run.hp < LOW_HP * run.max_hp else 0.9
    return {"Orichalcum???": 1.6, "Happy Flower???": 1.5, "Anchor???": 1.4, "Blood Vial???": 1.3, "Mango???": 1.0,
            "Venerable Tea Set???": 0.9}.get(name, 0.0)  # Snecko Eye??? gives only its drawback


def plan_fakes(shop: Shop, run: ShopRun) -> ShopPlan:
    """The best of the Fake Merchant's relics; the rest of the gold stays for a real shop."""
    best = [Purchase("relic", i, r.name, r.price, gain=g, why="a weak copy, but cheap") for i, r in enumerate(shop.relics)
            if r.name not in run.relics and (g := fake_gain(r.name, run)) >= FAKE_WORTH]
    buys, gold = [], run.gold
    for b in sorted(best, key=lambda b: (-b.gain, b.price)):
        if len(buys) < FAKE_MOST and gold - b.price >= FAKE_KEEPS:
            buys.append(b)
            gold -= b.price
    return ShopPlan(buys, "; ".join(f"{b.name} for {b.price} ({b.why})" for b in buys) or "none of these copies is worth the gold")


def plan(shop: Shop, run: ShopRun, best_relic: str | None = None) -> ShopPlan:
    """The purchases worth their price that together gain the most within the gold, best first."""
    def net(b: Purchase) -> float:
        return b.gain - b.price / GOLD_PER_POINT

    worth = [b for b in _score(shop, run, best_relic) if b.price <= run.gold and net(b) > 0]
    # A shop has about a dozen things, few of them worth buying: trying every set is instant.
    best: list[Purchase] = []
    best_net = 0.0
    for take in product((False, True), repeat=len(worth)):
        buys = [b for b, t in zip(worth, take) if t]
        if sum(b.price for b in buys) > run.gold or sum(b.kind == "potion" for b in buys) > run.potion_room:
            continue
        total = sum(net(b) for b in buys)
        if total > best_net:
            best, best_net = buys, total
    best.sort(key=net, reverse=True)
    if not best:
        return ShopPlan([], f"nothing worth buying with {run.gold} gold")
    return ShopPlan(best, "; ".join(f"{b.name} for {b.price} ({b.why})" for b in best))
