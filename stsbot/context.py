"""The user's game knowledge in context/: every card, relic and monster, the card tier list, and the
Ironclad play guide. Looked up by name (OCR names are matched loosely), so each LLM decision gets only
the entries it needs: the whole folder is far too big for one prompt.
"""

from __future__ import annotations

import difflib
import json
import re
from functools import lru_cache
from pathlib import Path

from . import ideas, newer

ROOT = Path(__file__).resolve().parent.parent
CONTEXT = ROOT / "context"


def _load(name: str) -> dict:
    p = CONTEXT / name
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower().rstrip("+"))


@lru_cache(maxsize=1)
def _data():
    cards = _load("sts2_cards.json").get("cards", [])
    tiers = _load("sts2_card_tiers.json")
    monsters = newer.update(_load("sts2_monsters.json").get("monsters", []))
    relics = _load("sts2_relics.json").get("relics", [])
    by_card = {_norm(c["name"]): c for c in newer.add_cards(cards)}
    tier_by_id = tiers.get("by_id", {})
    by_monster = {_norm(m["name"]): m for m in monsters}
    # Fakes ("Anchor???": 4 Block, the real Anchor: 10) get a key of their own, or they would hide the real ones.
    by_relic = {_norm(r["name"]) + ("?" if "?" in r["name"] else ""): r for r in relics}
    guide_path = CONTEXT / "ironclad_play_guide.md"
    guide = guide_path.read_text(encoding="utf-8") if guide_path.exists() else ""
    return by_card, tier_by_id, by_monster, by_relic, guide


def available() -> bool:
    return bool(_data()[0])


def _find(table: dict, name: str, cutoff: float = 0.8):
    key = _norm(name)
    if key in table:
        return table[key]
    m = difflib.get_close_matches(key, table.keys(), n=1, cutoff=cutoff)
    return table[m[0]] if m else None


def card(name: str) -> dict | None:
    return _find(_data()[0], name)


def is_new(name: str, text: str) -> bool:
    """A card on offer that the card list does not have (a game update). text: as read on screen; it tells a new card from a
    known one whose name was only misread, when the names are close."""
    if not available():
        return False
    c = card(name)
    if c is None or _norm(c["name"]) in (_norm(name), _norm(name[:-1])):
        return c is None
    like = [difflib.SequenceMatcher(None, _norm(text), _norm(c.get(k) or "")).ratio() for k in ("text", "text_upgraded")]
    return len(_norm(text)) > 8 and max(like) < 0.6


def proper_name(name: str) -> str:
    """The card's real name from an OCR read: "Body Slami" -> "Body Slam+" (the "+" is often read as t, i,
    l, f or 1), "Forgotten Ritu" -> "Forgotten Ritual". Unknown names come back unchanged."""
    name = name.strip()
    table = _data()[0]
    if more := re.search(r"\+\d+$", name):  # upgraded more than once (Wither+2): each step is a card of its own
        c = card(name[:more.start()])
        return (c["name"] if c else name[:more.start()]) + more[0]
    if _norm(name) in table:
        c = table[_norm(name)]
        return c["name"] + ("+" if name.endswith("+") else "")
    if len(name) > 3 and name[-1] in "tilf1|" and _norm(name[:-1]) in table:
        return table[_norm(name[:-1])]["name"] + "+"
    c = card(name)
    return c["name"] + ("+" if name.endswith("+") else "") if c else name


def tier(name: str) -> str | None:
    c = card(name)
    return _data()[1].get(c["id"]) if c else None


@lru_cache(maxsize=1)
def _pick_rates() -> dict:
    return _load("ironclad_pick_rates.json").get("cards", {})  # name: [won % when taken, runs, won % when skipped, runs]


def rated() -> bool:
    """Whether what taking a card did for real players takes the place of the tiers."""
    return ideas.on("winrates") and bool(_pick_rates())


def pick_rate(name: str) -> tuple[float, float] | None:
    """(percent of real players' runs won when the card was offered and taken, the same when it was offered and skipped)"""
    c = card(name)
    r = _pick_rates().get(c["name"]) if c else None
    return (r[0], r[2]) if r else None


@lru_cache(maxsize=1)
def _build_tiers() -> dict:
    """build: {card: (tier, value)}. The file has one line per card, with its value in each of "builds"."""
    d = _load("ironclad_build_tiers.json")
    tier_of = lambda v: next((t for t, low in d["tiers"].items() if v >= low), "D")
    return {b: {n: (tier_of(v[i]), v[i]) for n, v in d["cards"].items()} for i, b in enumerate(d.get("builds", []))}


def tier_list(build: str, committed_at) -> str | None:
    """The build whose own card tiers count now: the one the run has committed to, if there is a list for it."""
    if not (ideas.on("buildtiers") and committed_at and build):
        return None
    b = find_build(build) or build
    return b if b in _build_tiers() else None


def build_tier(name: str, build: str | None) -> tuple[str, float] | None:
    """The card's tier in this build's list, and the same as a value (a basic card is about 3)."""
    cards = _build_tiers().get(build or "", {})
    c = None if name.rstrip("+") in cards else card(name)
    t = cards.get(c["name"] if c else name.rstrip("+"))
    return (t[0], t[1]) if t else None


def monster(name: str) -> dict | None:
    return _find(_data()[2], name)


def is_monster(name: str) -> bool:
    """Exactly this name is in the monster list (monster() also takes names that are only close)."""
    return _norm(name) in _data()[2]


def relic(name: str, text: str = "") -> dict | None:
    """text: its description as read on screen. It decides between a relic and its fake of the same name."""
    table = _data()[3]
    real = _find({k: r for k, r in table.items() if not k.endswith("?")}, name)
    fake = _find({k[:-1]: r for k, r in table.items() if k.endswith("?")}, name)
    if not (real and fake) or _norm(real["name"]) != _norm(fake["name"]):
        return fake if fake and ("?" in name or not real) else real
    if text:
        like = [difflib.SequenceMatcher(None, _norm(r["text"]), _norm(text)).ratio() for r in (real, fake)]
        numbers = [set(re.findall(r"\d+", r["text"])) <= set(re.findall(r"\d+", text)) for r in (real, fake)]
        if numbers[0] != numbers[1]:
            return real if numbers[0] else fake
        if abs(like[0] - like[1]) > 0.1:
            return real if like[0] > like[1] else fake
    return fake if "?" in name else real


def relic_in(tooltip: str) -> dict | None:
    """The relic a tooltip is about: its name comes first, then its description."""
    words = tooltip.split()
    for k in (4, 3, 2, 1):
        if len(words) >= k and (r := relic(" ".join(words[:k]), " ".join(words[k:]))):
            return r
    return None


def card_line(name: str, rate: bool = False, build: str | None = None) -> str:
    """One line for a prompt: name, cost, type, tier, rules text (the upgraded text for "+" names). With the switch
    "winrates" there are no tiers; rate then adds what taking the card did for real players, where that is known.
    build: show the tier in this build's own list (see tier_list) in place of both."""
    c = card(name)
    if c is None:
        return f"{name}: (not in the card list)"
    up = name.strip().endswith("+")
    cost = c.get("cost_upgraded" if up else "cost")
    text = c.get("text_upgraded" if up else "text") or ""
    own = build_tier(name, build)
    t = f"{own[0]} for {build}" if own else None if rated() or build else tier(name)
    r = pick_rate(name) if rate and rated() and not own else None
    text = " ".join(text.split())  # one line: a two-line card text read as two prompt lines
    return (f"{name}: cost {cost if cost is not None else 'unplayable'}, {c.get('type', '?')}"
            + (f", tier {t}" if t else "") + f". {text}"
            + (f" [real runs: {r[0]:.0f}% won when it was taken, {r[1]:.0f}% when skipped: {r[0] - r[1]:+.0f}]" if r else ""))


@lru_cache(maxsize=1)
def _glossary() -> dict:
    known = (_load("sts2_monsters.json").get("meta") or {}).get("power_glossary") or {}
    return {**newer.POWERS, **known} if known else {}


def power_text(name: str) -> str:
    """What a power does, in one line ("" if the file does not say). A number in it is an example, not this enemy's."""
    return " ".join(str(_glossary().get(name, "")).split())


@lru_cache(maxsize=1)
def power_names() -> tuple[str, ...]:
    """Every power that a monster starts with or gives with a move."""
    out = set()
    for m in _data()[2].values():
        out |= {p.get("power") for p in m.get("starting_powers") or [] if isinstance(p, dict)}
        out |= {q.get("power") for x in m.get("moves") or [] for q in x.get("effects") or [] if isinstance(q, dict)}
    return tuple(sorted(p for p in out if isinstance(p, str) and len(p) > 2))


def monster_names() -> list[str]:
    return [m["name"] for m in _data()[2].values()]


def bosses(act: int | None = None) -> list[str]:
    """The names of the bosses (of one act)."""
    return [m["name"] for m in _data()[2].values() if m.get("type") == "boss"
            and (act is None or any(str(a).startswith(f"Act {act} ") for a in m.get("acts") or []))]


def boss_note(name: str) -> str:
    """What waits at the end of the act, for decisions on the way there: HP, powers, attacks and their order."""
    m = monster(name) if name else None
    if m is None:
        return ""
    attacks = [f"{x['name']} {x['damage']}" + (f" x{x['hits']}" if (x.get("hits") or 1) > 1 else "")
               for x in m.get("moves") or [] if x.get("damage")]
    gains = sorted({str(q.get("power")) for x in m.get("moves") or [] for q in x.get("effects") or []
                    if q.get("type") == "apply_power" and q.get("target") == "self"})
    order = next((p for p in m.get("pattern") or [] if "\u2192" in p), "")
    powers = ", ".join(f"{p.get('power')} {p.get('amount')}" for p in m.get("starting_powers") or [])
    return (f"This act's boss: {m['name']}, {(m.get('hp') or {}).get('max', '?')} HP"
            + (f"; starts with {powers}" if powers else "") + (f"; attacks: {', '.join(attacks)}" if attacks else "")
            + (f"; gains {', '.join(gains)}" if gains else "") + (f"; order: {order}" if order else "")
            + ". The deck must beat it, and the fights before it too.")


def monster_line(name: str) -> str:
    m = monster(name)
    if m is None:
        return ""
    moves = []
    for mv in (m.get("moves") or [])[:6]:
        if isinstance(mv, dict):
            label = mv.get("name") or mv.get("id") or ""
            desc = mv.get("text") or mv.get("description") or mv.get("effects") or ""
            moves.append(f"{label}: {json.dumps(desc, ensure_ascii=False)[:120] if not isinstance(desc, str) else desc[:120]}")
    powers = ", ".join(f"{p.get('power')} {p.get('amount')}" for p in (m.get("starting_powers") or [])
                       if isinstance(p, dict))
    return f"{m['name']} ({m.get('type', '?')})" + (f"; powers: {powers}" if powers else "") + \
        (f"; moves: {' | '.join(moves)}" if moves else "")


def relic_line(name: str) -> str:
    r = relic(name)
    return f"{r['name']}: {r.get('text', '')}" if r else ""


def guide_section(title_start: str) -> str:
    """A '## ...' section of the play guide whose title starts with the given words."""
    guide = _data()[4]
    parts = re.split(r"(?m)^## ", guide)
    for p in parts:
        if p.lower().startswith(title_start.lower()):
            return "## " + p.strip()
    return ""


@lru_cache(maxsize=1)
def _map_guide() -> str:
    p = CONTEXT / "map_pathing_guide.md"
    return p.read_text(encoding="utf-8") if p.exists() else ""


def map_guide_section(number: str) -> str:
    """A '## N. ...' section of the map pathing guide (number like "4.")."""
    for p in re.split(r"(?m)^## ", _map_guide()):
        if p.startswith(number + " ") or p.startswith(number):
            if p.split(" ", 1)[0] == number:
                return "## " + p.strip()
    return ""


BUILD_SECTIONS = {
    "Exhaust / infinite": "Build 1",
    "Self-damage": "Build 2",
    "Strength": "Build 3",
    "Barricade": "Build 4",
}


# One guide file per build in context/builds/ (user's choice, 2026-11-14): until a build is committed the
# prompts use overview.md; once committed, only that build's file. Each file's "# Title" is the build's name and
# its "Key cards" / "Good cards" sections say which cards count as the build's pieces. Adding a file adds a build.
BUILDS_DIR = CONTEXT / "builds"


def _norm_build(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower())


def build_files() -> dict[str, Path]:
    """Build name (the file's first '# ' line) -> its file; overview.md is not a build."""
    out = {}
    if BUILDS_DIR.exists():
        for p in sorted(BUILDS_DIR.glob("*.md")):
            if p.stem.lower() == "overview":
                continue
            first = next((l for l in p.read_text(encoding="utf-8").splitlines() if l.startswith("# ")), "")
            out[first[2:].strip() or p.stem.replace("_", " ").title()] = p
    return out


def build_names() -> list[str]:
    return list(build_files())


def find_build(name: str) -> str | None:
    """The build's own name for a loosely written one ('Self-damage' -> 'Self Damage', 'Exhaust / infinite' ->
    'Exhaust')."""
    if not name or name == "flexible":
        return None
    n = _norm_build(name)
    names = build_names()
    for b in names:
        if _norm_build(b) == n:
            return b
    for b in names:
        if _norm_build(b) and (_norm_build(b) in n or n in _norm_build(b)):
            return b
    return None


def _section_of(text: str, title_start: str) -> str:
    for part in re.split(r"(?m)^## ", text):
        if part.lower().startswith(title_start.lower()):
            return "## " + part.strip()
    return ""


def overview_text() -> str:
    p = BUILDS_DIR / "overview.md"
    return p.read_text(encoding="utf-8").strip() if p.exists() else ""


def build_section(build: str, heading: str) -> str:
    b = find_build(build)
    return _section_of(build_files()[b].read_text(encoding="utf-8"), heading) if b else ""


@lru_cache(maxsize=1)
def _card_name_patterns():
    # The starting cards are left out (a guide saying "every Strike drawn" is not asking for Strikes), and names
    # must be written with capitals as in the game ("stack Vulnerable" is not the card Stack).
    basics = {"Strike", "Defend", "Bash"}
    names = sorted({c["name"] for c in _data()[0].values() if len(c["name"]) > 3 and c["name"] not in basics},
                   key=len, reverse=True)
    return [(n, re.compile(r"\b" + re.escape(n) + r"\b")) for n in names]


@lru_cache(maxsize=64)
def _cards_in(text: str) -> frozenset:
    found, rest = set(), text
    for n, pat in _card_name_patterns():
        if pat.search(rest):
            found.add(n)
            rest = pat.sub(" ", rest)  # "Perfected Strike" is not also counted as "Strike"
    return frozenset(found)


def cards_named(text: str) -> frozenset:
    """Card names written in a text, with capitals as in the game; not the starting Strike, Defend and Bash."""
    return _cards_in(text)


def build_cards(build: str, heading: str = "Key cards") -> frozenset:
    """Card names mentioned in a section of the build's file."""
    return _cards_in(build_section(build, heading))


def bot_rules() -> str:
    return _section_of(overview_text(), "Rules for the bot") or guide_section("Rules for the bot")


def build_overview() -> str:
    return _section_of(overview_text(), "Build types at a glance") or guide_section("Build types at a glance")


def build_guide(build: str) -> str:
    """The build's whole file, else its section of the single old guide."""
    b = find_build(build)
    if b:
        return build_files()[b].read_text(encoding="utf-8").strip()
    key = BUILD_SECTIONS.get(build)
    return guide_section(key) if key else ""
