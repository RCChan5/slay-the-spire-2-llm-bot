"""The LLM's decisions: which card to play next in a fight, and which card to take (or skip) as a reward.

The user's rules: the LLM has the final say. In fights it sees the whole hand with the real card text
(context/), the enemies' intents and known moves, and the simulator's best few orders with the damage
each would take and deal; it should avoid HP loss when attacks come, spend all energy and cards unless a
play is harmful, and is asked again after every play (a drawn or added card changes the hand). Its
answer must be legal (a card in hand, energy to pay, a living target); after two illegal answers the
simulator's choice is played.

Card picks: it leans toward a build early, commits by floor 4-6 (the play guide's build rules), then
skips cards that do not serve the build, watching what the deck lacks (damage, block, AoE, draw).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from . import context as cx
from .review import learned_rules
from . import giant, llm
from .cards import parse
from .planner import Action, Plan, describe
from .screen import Combat
from . import shop as sh

OLD_BUILDS = ["Exhaust / infinite", "Self-damage", "Strength", "Barricade", "Strike"]


def builds() -> list[str]:
    """The builds the LLM may choose: one per file in context/builds/ (the old fixed list without the folder)."""
    return (cx.build_names() or OLD_BUILDS) + ["flexible"]


BUILDS = builds()
# The same builds in builds.py (which counts the deck's pieces for each).
BUILD_IDS = {"Exhaust / infinite": "exhaust", "Self-damage": "self_damage", "Strength": "strength",
             "Barricade": "block", "Strike": "strike"}
STRIKE_NOTE = ("Strike build: many cards named Strike plus cards that reward them (Perfected Strike: +damage per "
               "Strike in the deck; Hellraiser: every Strike drawn is played for free; Pommel Strike, Twin Strike, "
               "Ashen Strike, Setup Strike, Wild Strike). The starting Strikes count toward it.")


def build_pieces(build: str, deck) -> int:
    """Key cards of this build in the deck, from the build file's "Key cards" section (the old built-in lists
    when there is no file). For Strike the starting Strikes count a little (every 3 is one piece)."""
    key = cx.build_cards(build, "Key cards") if cx.find_build(build) else None
    if key is None:
        from .builds import deck_builds
        bid = BUILD_IDS.get(build)
        n = len(deck_builds(deck.cards).pieces.get(bid, [])) if bid else 0
    else:
        n = sum(1 for d in deck.cards if d.name.rstrip("+") in key)
    if "strike" in build.lower():
        n += sum(1 for d in deck.cards if d.name.rstrip("+") in ("Strike", "Strike+")) // 3
    return n


def good_pieces(build: str, deck) -> int:
    """'Good cards' of this build in the deck (shown to the LLM; they do not decide a commitment)."""
    good = cx.build_cards(build, "Good cards") if cx.find_build(build) else frozenset()
    return sum(1 for d in deck.cards if d.name.rstrip("+") in good)


def sane_build(build: str, new_build: str, deck, picked) -> str:
    """A new build needs at least one piece in the deck, counting the card being taken (the LLM once
    switched to Self-damage with no Self-damage card at all). Otherwise the old build (or flexible) stays."""
    if new_build == "flexible":
        return new_build
    from types import SimpleNamespace
    cards = list(deck.cards) + ([SimpleNamespace(name=picked.name, text=picked.text)] if picked is not None else [])
    if build_pieces(new_build, SimpleNamespace(cards=cards)) > 0:
        return new_build
    return build if build != new_build and build_pieces(build, deck) > 0 else "flexible"


def canonical_build(answer: str, current: str) -> str:
    """The LLM's build answer as one of the build names, 'flexible', or the current build if it is unclear."""
    if "flexible" in str(answer).lower():
        return "flexible"
    found = cx.find_build(str(answer))
    if found:
        return found
    return next((b for b in builds() if b.lower() in str(answer).lower() or str(answer).lower() in b.lower()), current)


def committed_build(build: str, committed_at) -> str | None:
    """The build the deck is committed to (with its file), or None while flexible."""
    if not committed_at or not build or build == "flexible":
        return None
    return cx.find_build(build) or (build if build in OLD_BUILDS else None)


def guide_for(build: str, committed_at, deck) -> str:
    """The user's rule (2026-11-14): overview.md until a build is committed, then only that build's file."""
    b = committed_build(build, committed_at)
    if b and build_pieces(b, deck) > 0:
        text = cx.build_guide(b)
        if text:
            return text
    text = cx.overview_text()
    if text:
        names = ", ".join(builds()[:-1])
        return text + f"\n\nBuilds to choose from (one guide each): {names}."
    return "\n\n".join(x for x in (cx.build_overview(), cx.bot_rules()) if x)


def lock_build(build: str, committed_at, new_build: str, deck) -> str:
    """A committed build stays, unless the deck has no piece of it at all (a commitment made too early, with
    nothing to go on: the LLM committed to Exhaust with no Exhaust card while the deck was full of Strikes)."""
    if committed_at and build != "flexible" and build_pieces(build, deck) > 0:
        return cx.find_build(build) or build  # under its name in context/builds ("Exhaust / infinite" -> "Exhaust")
    return new_build


COMMIT_BY_FLOOR = 6


# ---------- fights
FIGHT_SYSTEM = """You are playing Slay the Spire 2 as the Ironclad. Decide the order to play the cards in hand this turn.

Rules, in priority order:
1. Avoid losing HP. If enemies will attack, block enough to take as little damage as possible, unless killing an attacker this turn prevents at least as much damage as blocking would.
2. Spend all energy and play every useful card by the end of the turn. Only hold a card if playing it is harmful (for example self-damage that would leave HP unsafe).
3. Play Powers first unless lethal or a big incoming attack needs an answer now. Play draw cards before spending energy on attacks.
4. Apply Vulnerable before attacks; finish enemies that can die.
5. Only play cards that are in the hand and whose cost fits the energy left. Unplayable cards cannot be played.
6. Trust the incoming damage and the intents read from the screen. An enemy's known moves are background only:
   do not assume an attack the screen does not show. When no damage is coming, do not block: deal damage.

The simulator lists its best orders with predicted results; use them as advice, you decide.
Reply with JSON only: {"plan": [{"card": "<card name from hand>", "target": <enemy number or 0 for none>}, ...], "reason": "<one short sentence>"}.
An empty plan means end the turn now."""


def _enemy_lines(c: Combat, names: list[str]) -> list[str]:
    out = []
    for i, e in enumerate(c.enemies, 1):
        name = names[i - 1] if i - 1 < len(names) and names[i - 1] else "enemy"
        intent = (f"attacks for {e.intent_damage}" + (f" x{e.intent_hits}" if e.intent_hits > 1 else "")
                  if e.incoming else ("not attacking" if e.intent_attack is False
                                      else "no attack number shown (probably not attacking this turn)"))
        st = ", ".join(f"{k} {v}" for k, v in e.statuses.items())
        slip = e.statuses.get("Slippery", 0)
        out.append(f"{i}. {name}: {e.hp}/{e.max_hp} HP" + (f", {e.block} block" if e.block else "")
                   + f", {intent}" + (f", statuses: {st}" if st else ""))
        if slip:
            out.append(f"   SLIPPERY {slip}: its next {slip} hits deal only 1 damage each. Use cheap or multi-hit "
                       "attacks first (Whirlwind, Twin Strike, Thunderclap, Pommel Strike) to use the stacks up; save "
                       "big single hits (Bash, Heavy Blade) for after. Block is still worth playing.")
        cap = e.statuses.get("Hard to Kill", 0)
        if cap:
            out.append(f"   HARD TO KILL {cap}: no single hit takes more than {cap} HP. Big hits (Bash, Ultimate Strike) "
                       "are wasted on it; use several small or multi-hit attacks.")
        shell = e.statuses.get("Hardened Shell")
        if shell is not None:
            out.append(f"   HARDENED SHELL: it can lose only {shell} more HP this turn. Spend the energy beyond that on "
                       "block, Powers or other enemies.")
        eruption = giant.prompt_line(e, name)
        if eruption:
            out.append(eruption)
        known = cx.monster_line(name) if name != "enemy" else ""
        if known:
            out.append(f"   known: {known}")
    return out


def shown_now(card) -> str:
    """The damage and block printed on the card in this fight, where Strength and the like changed them."""
    d, e = cx.card(card.name), card.effects
    if d is None or e is None or not e.known:
        return ""
    base = parse(d.get("text_upgraded" if card.name.endswith("+") else "text") or "", str(d.get("type", "")).title())
    now = [f"{getattr(e, a)} {a}" for a in ("damage", "block") if getattr(base, a) and getattr(e, a) != getattr(base, a)]
    return f" (RIGHT NOW it gives {' and '.join(now)}, with your statuses counted)" if now else ""


def fight_prompt(c: Combat, options: list[Plan], names: list[str], relics: list[str], new_cards: list[str] = (),
                 build_plan: str = "") -> str:
    incoming = sum(e.incoming for e in c.enemies if e.hp > 0)
    lines = [f"Turn {c.turn}. HP {c.hp}/{c.max_hp}, block {c.block}, energy {c.energy}/{c.max_energy}."
             + (f" Your statuses: {', '.join(f'{k} {v}' for k, v in c.statuses.items())}." if c.statuses else ""),
             f"Incoming damage this enemy turn: {incoming} (read from the intents on screen)"
             + (". Nothing is attacking: spend the turn on damage, Powers and setup, not block." if incoming == 0 else "."),
             "", "Hand:"]
    for card in c.hand:
        line = cx.card_line(card.name)
        if cx.card(card.name) is None and card.effects is not None and card.effects.text:
            line = f"{card.name}: (not in the card list; its text read on screen) {card.effects.text}"
        line += shown_now(card)
        if card.x_cost:
            line += " (X cost: spends ALL energy left; its effect repeats once per energy spent)"
        e = card.effects
        if e is not None and (e.end_loss or e.end_hurt or e.loss_per_card):
            line += (" (HURTS YOU at the end of the turn while in hand"
                     + (f"; playing it for {card.cost} energy gets rid of it" if card.cost is not None else "") + ")")
        if e is not None and e.self_loss:
            line += (f" (COSTS {e.self_loss} HP each time: it would KILL you now, never play it)" if e.self_loss >= c.hp else
                     f" (COSTS {e.self_loss} HP each time: only for a kill or a block that saves more HP than that)")
        if e is not None and e.condition:
            line += f" (only playable if {e.condition})"
        lines.append(f"- {line}" + (f" (cost read on screen: {card.cost})" if card.cost is not None else ""))
    if new_cards:
        lines.append(f"Just drawn (new since your last plan): {', '.join(new_cards)}. Re-plan the order with them.")
    lines += ["", "Enemies:"] + _enemy_lines(c, names)
    if relics:
        lines += ["", "Relics: " + "; ".join(cx.relic_line(r) or r for r in relics)]
    if build_plan:
        lines += ["", "The deck's build, how to play it in fights:", build_plan]
    rules = learned_rules()
    if rules:
        lines += ["", "Rules learned from past runs (follow them):"] + [f"- {r}" for r in rules]
    for p in options if incoming else []:
        d = describe(c, p)
        m = re.search(r"kill (\d+), take (\d+) of", d)
        if m and int(m.group(1)) > 0 and int(m.group(2)) < incoming:
            lines += ["", f"A kill this turn stops attacks: '{d}' takes {m.group(2)} instead of {incoming}. "
                          "Prefer the kill over blocking (rule 1)."]
            break
    lines += ["", "Simulator's best orders:"]
    for k, p in enumerate(options[:4], 1):
        lines.append(f"{k}. {describe(c, p)}")
    return "\n".join(lines)


@dataclass
class FightChoice:
    action: Action | None  # None: end the turn
    reason: str
    source: str  # "llm" or "simulator"
    rest: list = field(default_factory=list)  # the LLM's later plays this turn: [(card name, target 0-based or None)]


def _match_card(name: str, c: Combat, energy: int) -> int | None:
    names = [h.name for h in c.hand]
    if name in names:
        i = names.index(name)
    else:
        m = difflib.get_close_matches(name, names, n=1, cutoff=0.7)
        if not m:
            return None
        i = names.index(m[0])
    card = c.hand[i]
    e = card.effects or parse("", "")
    if card.x_cost:
        return None if e.unplayable or energy < 1 else i
    removes_pain = (e.end_loss or e.end_hurt or e.loss_per_card) and card.cost is not None
    if (e.unplayable and not removes_pain) or (card.cost if card.cost is not None else 99) > energy:
        return None
    return i


def _rest(plan) -> list:
    out = []
    for step in plan[1:]:
        if isinstance(step, dict) and step.get("card"):
            try:
                t = int(step.get("target")) - 1
            except (TypeError, ValueError):
                t = None
            out.append((str(step["card"]), t))
    return out


def _wasted_block(c: Combat, e) -> bool:
    """A card that only gives block, played when nothing attacks and an attack could be played instead."""
    if e is None or not e.block or sum(en.incoming for en in c.enemies if en.hp > 0) > 0:
        return False
    if e.damage or e.draw or e.energy or e.strength or e.vulnerable or e.weak or e.upgrades_hand or e.exhaust:
        return False
    return any(h.effects is not None and h.effects.damage and not h.effects.unplayable
               and (h.cost if h.cost is not None else 99) <= c.energy for h in c.hand)


def decide_fight(c: Combat, options: list[Plan], names: list[str], relics: list[str], fallback: Plan,
                 new_cards: list[str] = (), build_plan: str = "") -> FightChoice:
    user = fight_prompt(c, options, names, relics, new_cards, build_plan)
    for attempt in range(2):
        ans = llm.ask(FIGHT_SYSTEM, user, kind=f"fight, turn {c.turn}" + (", new cards" if new_cards else ""))
        if not isinstance(ans, dict):
            break
        plan = ans.get("plan")
        reason = str(ans.get("reason", ""))[:200]
        if plan == [] or plan is None:
            playable = [h.name for h in c.hand if _match_card(h.name, c, c.energy) is not None]
            if attempt == 0 and c.energy > 0 and playable and fallback.actions:
                # Seen live: "end turn" with 1 energy and a Strike in hand, which the simulator wanted to play.
                # Ask once more, saying what is left; the second answer stands (the LLM has the final say).
                user += (f"\n\nYou chose to end the turn with {c.energy} energy left, but these cards can still be "
                         f"played: {', '.join(dict.fromkeys(playable))}. The simulator would play "
                         f"{c.hand[fallback.actions[0].card].name}. Use all energy unless a card is harmful. "
                         "Choose again.")
                continue
            return FightChoice(None, reason or "end turn", "llm")
        first = plan[0] if isinstance(plan, list) and plan else None
        if isinstance(first, dict):
            i = _match_card(str(first.get("card", "")), c, c.energy)
            if i is not None:
                e = c.hand[i].effects
                alive = [j for j, en in enumerate(c.enemies) if en.hp > 0]
                t = None
                if e is not None and e.needs_target and alive:
                    try:
                        t = int(first.get("target", 0)) - 1
                    except (TypeError, ValueError):
                        t = -1
                    if t not in alive:
                        t = min(alive, key=lambda j: c.enemies[j].hp)  # a bad target: the weakest living enemy
                if attempt == 0 and _wasted_block(c, e):
                    # Seen live (with an earlier 8B model): it blocks against attacks that are not coming. Ask once more,
                    # saying so; its second answer stands (the LLM has the final say).
                    user += (f"\n\nYour plan starts with {c.hand[i].name}, a block card, but no damage is coming this "
                             "turn: block is wasted. Choose again: attacks, Powers or setup first.")
                    continue
                return FightChoice(Action(i, t), reason, "llm", _rest(plan))
        user += ("\n\nYour last answer was not a legal play (card not in hand, too expensive, or unplayable). "
                 "Choose again from the hand above.")
    a = fallback.actions[0] if fallback.actions else None
    return FightChoice(a, "simulator (the LLM gave no legal play)", "simulator")


# ---------- card rewards
PICK_SYSTEM = """You choose card rewards in Slay the Spire 2 as the Ironclad, following the play guide below.

Decide which build the deck is going for (one of the builds listed below the guide), using the guide's build rules. Commit only to a build the deck already has pieces for (the build progress below); with no pieces yet, stay "flexible" and pick for survival and for a build the offered cards can start. Before floor 4 you may stay "flexible" and pick for Act 1 survival (front-loaded damage and AoE, S and A tier first). By floor 6, if the deck leans to a build, commit to it and stick with it: from then on take only cards that serve that build or fill a real gap the deck shows (damage, block, AoE, draw), and skip everything else. Skipping is often right: every extra card makes the deck slower. Never take D or F tier cards unless they are core to the current build.

Reply with JSON only: {"pick": "<exact card name from the offer>" or "skip", "build": "<build name or flexible>", "reason": "<one short sentence>"}."""


def deck_stats(deck) -> str:
    dmg = blk = aoe = draw = scaling = 0
    for d in deck.cards:
        e = parse(d.text, d.kind)
        dmg += bool(e.damage)
        blk += bool(e.block)
        aoe += bool(e.all_enemies and e.damage)
        draw += bool(e.draw)
        scaling += bool(e.strength or d.kind == "Power")
    return (f"{len(deck.cards)} cards: {dmg} deal damage, {blk} give block, {aoe} hit all enemies, {draw} draw, "
            f"{scaling} scale (Strength or Powers).")


def pick_prompt(offers, deck, floor: int, build: str, committed_at: int | None, can_skip: bool, hp: int, max_hp: int,
                relics: list[str] = ()) -> str:
    guide = guide_for(build, committed_at, deck)
    names = ", ".join(sorted(d.name for d in deck.cards))
    rules = learned_rules()
    if rules:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in rules)
    lines = [guide, "", f"Floor {floor}. HP {hp}/{max_hp}.",
             f"Current build: {build}" + (f" (committed on floor {committed_at}; stick to it)" if committed_at
                                          and build_pieces(build, deck) > 0 else
                                          " (committed, but the deck has no card of it: you may change it)"
                                          if committed_at else ""),
             f"Deck: {names}", "Deck summary: " + deck_stats(deck),
             "Builds and progress (key cards / good cards in the deck): "
             + ", ".join(f"{b} {build_pieces(b, deck)}/{good_pieces(b, deck)}" for b in builds()[:-1])]
    if relics:
        lines.append("Relics: " + "; ".join(cx.relic_line(r) or r for r in relics))
    lines += ["", "Offered cards:"]
    for o in offers:
        lines.append(f"- {cx.card_line(o.name)}")
    if not can_skip:
        lines.append("\nThis offer cannot be skipped: you must pick one card.")
    elif floor >= COMMIT_BY_FLOOR and build == "flexible":
        lines.append(f"\nIt is floor {floor}: commit to a build now.")
    return "\n".join(lines)


@dataclass
class PickChoice:
    pick: int | None  # index into offers, None = skip
    build: str
    reason: str
    source: str


def decide_pick(offers, deck, floor: int, build: str, committed_at: int | None, can_skip: bool, hp: int,
                max_hp: int, fallback_pick: int | None, relics: list[str] = ()) -> PickChoice:
    ans = llm.ask(PICK_SYSTEM, pick_prompt(offers, deck, floor, build, committed_at, can_skip, hp, max_hp, relics),
                  kind=f"card pick, floor {floor}")
    if isinstance(ans, dict):
        new_build = str(ans.get("build", build))
        new_build = canonical_build(new_build, build)
        new_build = lock_build(build, committed_at, new_build, deck)  # committed: stays (unless it has no pieces)
        reason = str(ans.get("reason", ""))[:200]
        pick = str(ans.get("pick", "")).strip()
        if pick.lower() == "skip":
            if can_skip:
                return PickChoice(None, sane_build(build, new_build, deck, None), reason, "llm")
        else:
            names = [o.name for o in offers]
            m = difflib.get_close_matches(pick, names, n=1, cutoff=0.6)
            if m:
                k = names.index(m[0])
                return PickChoice(k, sane_build(build, new_build, deck, offers[k]), reason, "llm")
    return PickChoice(fallback_pick, build, "rules (the LLM gave no usable answer)", "rules")


# ---------- a card from a pile (Headbutt: "Choose a card to put on top of your Draw Pile", and the like)
PILE_SYSTEM = """In a Slay the Spire 2 fight, a card's effect asks the bot (playing the Ironclad) to choose one card from a
pile, shown in a row. Read the prompt and the cards, and pick the card that helps most for what the prompt does: for
"top of your Draw Pile" it is the card drawn first next turn, so pick what next turn needs most (big damage, block
against a big attack, a key Power or draw). Never pick a curse or status card unless nothing else is offered.

Reply with JSON only: {"pick": "<exact card name>", "reason": "<one short sentence>"}."""


def decide_pile_pick(prompt: str, cards: list[str], c: Combat, names: list[str], fallback: int) -> tuple[int, str, str]:
    incoming = sum(e.incoming for e in c.enemies if e.hp > 0)
    lines = [f"Prompt: {prompt}", f"HP {c.hp}/{c.max_hp}, incoming damage this enemy turn: {incoming}.", "",
             "Enemies:"] + _enemy_lines(c, names) + ["", "Cards to choose from:"]
    lines += [f"- {cx.card_line(n)}" for n in cards]
    ans = llm.ask(PILE_SYSTEM, "\n".join(lines), kind="pile pick")
    if isinstance(ans, dict):
        m = difflib.get_close_matches(str(ans.get("pick", "")).strip(), cards, n=1, cutoff=0.5)
        if m:
            return cards.index(m[0]), str(ans.get("reason", ""))[:200], "llm"
    return fallback, "the highest-rated card (the LLM gave no usable answer)", "rules"


# ---------- a card from the deck for an effect (Enchant, Transform, ...)
DECK_SELECT_SYSTEM = """In Slay the Spire 2 (playing the Ironclad), an effect asks to choose a card from the deck. Read the
prompt and what the effect does, and pick the card it helps most: for an enchantment that adds damage, the attack
played most often or that hits several times; for a transform, the weakest card (a Strike or Defend); for a duplicate,
the best card for the build. Never pick a curse for a buff.

Reply with JSON only: {"pick": "<exact card name>", "reason": "<one short sentence>"}."""


def decide_deck_select(prompt: str, effect: str, cards: list[str], deck, build: str, fallback: int) -> tuple[int, str, str]:
    lines = [f"Prompt: {prompt}", f"What it does: {effect or '(not shown)'}", f"Build: {build}.",
             "Deck summary: " + deck_stats(deck), "", "Cards to choose from:"]
    lines += [f"- {cx.card_line(n)}" for n in dict.fromkeys(cards)]
    ans = llm.ask(DECK_SELECT_SYSTEM, "\n".join(lines), kind="deck select")
    if isinstance(ans, dict):
        m = difflib.get_close_matches(str(ans.get("pick", "")).strip(), cards, n=1, cutoff=0.5)
        if m:
            return cards.index(m[0]), str(ans.get("reason", ""))[:200], "llm"
    return fallback, "first card (the LLM gave no usable answer)", "rules"


# ---------- events ("?" rooms)
EVENT_SYSTEM = """You choose an option at an event ("?" room) in Slay the Spire 2 for a bot playing the Ironclad.
Read the event's story text and every option. Weigh what each option costs (HP, max HP, gold, curses or bad cards
added to the deck) against what it gives (relics, card choices, upgrades, removals, gold, healing), given the run's
HP, gold, deck and build. Avoid options that could kill the bot or leave HP dangerously low before the next fight.
Curses are bad unless the option's reward is large. Removing a Strike or Defend is good. An option marked locked
or that the bot cannot afford cannot be chosen.

Reply with JSON only: {"option": <option number>, "reason": "<one short sentence>"}."""


def event_prompt(title: str, story: str, options: list[tuple[str, str]], deck, floor: int, build: str,
                 hp: int, max_hp: int, gold: int) -> str:
    lines = [f"Event: {title}", f"Story: {story or '(no text read)'}", "",
             f"Floor {floor}. HP {hp}/{max_hp} ({hp_note(hp, max_hp)}), gold {gold}. Build: {build}.",
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck)]
    rules = learned_rules()
    if rules:
        lines += ["", "Rules learned from past runs:"] + [f"- {r}" for r in rules]
    lines += ["", "Options:"]
    for k, (t, txt) in enumerate(options, 1):
        lines.append(f"{k}. {t}: {txt}")
    return "\n".join(lines)


@dataclass
class EventChoice:
    option: int
    reason: str
    source: str


def hp_note(hp: int, max_hp: int) -> str:
    """HP in plain words, so the model cannot take full HP for low (seen: 'rest when HP is low' at 80/80)."""
    missing = max(0, max_hp - hp)
    if missing == 0:
        return "HP is FULL: healing is worth nothing now"
    if hp / max(1, max_hp) >= 0.75:
        return f"HP is high, only {missing} missing: healing is worth little"
    if hp / max(1, max_hp) >= 0.4:
        return f"{missing} HP missing"
    return f"HP is LOW, {missing} missing: healing matters"


def heal_only(text: str) -> bool:
    """An option whose only gain is healing (it may also cost something)."""
    t = text.lower()
    gains = re.search(r"\b(gain|obtain|upgrade|remove|transform|relic|card|gold|max-hp|potion)\b", t.replace("max hp", "max-hp"))
    return bool(re.search(r"\bheal", t)) and not gains


def decide_event(title: str, story: str, options: list[tuple[str, str]], deck, floor: int, build: str,
                 hp: int, max_hp: int, gold: int, fallback: int) -> EventChoice:
    user = event_prompt(title, story, options, deck, floor, build, hp, max_hp, gold)
    for attempt in range(2):
        ans = llm.ask(EVENT_SYSTEM, user, kind=f"event: {title}")
        if not isinstance(ans, dict):
            break
        try:
            k = int(ans.get("option"))
        except (TypeError, ValueError):
            k = 0
        if 1 <= k <= len(options):
            if attempt == 0 and hp >= 0.9 * max_hp and heal_only(f"{options[k - 1][0]}: {options[k - 1][1]}"):
                user += (f"\n\nYou chose '{options[k - 1][0]}', whose only gain is healing, but HP is {hp}/{max_hp}: "
                         "almost nothing to heal. Choose again, weighing what the other options give.")
                continue
            return EventChoice(k - 1, str(ans.get("reason", ""))[:200], "llm")
    return EventChoice(fallback, "rules (the LLM gave no usable answer)", "rules")


# ---------- treasure relics
RELIC_SYSTEM = """You choose a relic from a treasure chest in Slay the Spire 2 for a bot playing the Ironclad, following
the play guide below. Pick the relic that helps this deck most: first what serves the build it is going for, then
what fixes the deck's gaps (damage, block, AoE, draw, energy), then general power.

The build: if the deck is not committed yet ("flexible"), a relic that strongly favours one build (for example a
relic that rewards Exhausting, losing HP, gaining Strength, or keeping Block) can decide the build, more so early
in the run. Then name that build. A committed build never changes.

Reply with JSON only: {"pick": "<exact relic name>", "build": "<one of the builds named in the guide, or flexible>", "reason": "<one short sentence>"}."""


def relic_prompt(relics: list[tuple[str, str]], deck, floor: int, build: str, committed_at: int | None,
                 hp: int, max_hp: int, owned: list[str] = (), place: str = "chest") -> str:
    guide = guide_for(build, committed_at, deck)
    rules = learned_rules()
    if rules:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in rules)
    lines = [guide, "", f"Floor {floor}. HP {hp}/{max_hp}.",
             f"Current build: {build}" + (f" (committed on floor {committed_at}; it stays)" if committed_at else ""),
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck), "",
             *(["Relics already owned: " + ", ".join(owned), ""] if owned else []),
             f"Relics in the {place}:"]
    for name, text in relics:
        known = cx.relic_line(name)
        lines.append(f"- {known or name + ': ' + text}")
    if len(relics) == 1:
        lines.append("\nThere is only this relic: take it, and say which build it points to.")
    return "\n".join(lines)


@dataclass
class RelicChoice:
    pick: int
    build: str
    reason: str
    source: str


def decide_relic(relics: list[tuple[str, str]], deck, floor: int, build: str, committed_at: int | None,
                 hp: int, max_hp: int, owned: list[str] = (), place: str = "chest") -> RelicChoice:
    """place: "chest" (treasure room) or "shop"."""
    system = RELIC_SYSTEM if place == "chest" else RELIC_SYSTEM.replace("a treasure chest", f"a {place}")
    ans = llm.ask(system, relic_prompt(relics, deck, floor, build, committed_at, hp, max_hp, owned, place),
                  kind=f"relic, floor {floor}")
    if isinstance(ans, dict):
        new_build = str(ans.get("build", build))
        new_build = canonical_build(new_build, build)
        new_build = lock_build(build, committed_at, new_build, deck)
        names = [n for n, _ in relics]
        m = difflib.get_close_matches(str(ans.get("pick", "")).strip(), names, n=1, cutoff=0.5)
        return RelicChoice(names.index(m[0]) if m else 0, new_build, str(ans.get("reason", ""))[:200],
                           "llm" if m else "rules")
    return RelicChoice(0, build, "the first relic (the LLM gave no usable answer)", "rules")


# ---------- shops
SHOP_SYSTEM = """You decide what to buy in a Slay the Spire 2 shop for a bot playing the Ironclad, following the play
guide below. You may buy several things, one, or nothing: gold can be kept for the next shop.

Rules, in priority order:
1. The prices of everything you buy must add up to no more than the gold.
2. A key card of the deck's build comes first. Never buy a card that neither serves the build nor fills a gap the deck
   shows (damage, block, AoE, draw): every extra card makes the deck slower.
3. Card removal is strong while the deck has curses, Strikes or Defends.
4. A relic helps in every fight: buy one that fits the build or fixes a gap.
5. Potions are for gold nothing better needs, more so when HP is low. One potion slot always stays free.

List the purchases best first. Write "Card removal" to pay for removing a card (the bot picks which).
Reply with JSON only: {"buy": ["<exact name from the shop>", ...], "reason": "<one short sentence>"}. An empty list means buy nothing."""


def shop_prompt(shop: sh.Shop, run: sh.ShopRun, rules: sh.ShopPlan, relic: str | None = None) -> str:
    deck = run.deck
    guide = guide_for(run.build, run.committed_at, deck)
    shops = cx.map_guide_section("5.")  # the user's pathing guide on shops and gold
    if shops:
        guide += "\n\n" + shops
    learned = learned_rules()
    if learned:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in learned)
    room = run.potion_room
    lines = [guide, "", f"Floor {run.floor}. HP {run.hp}/{run.max_hp} ({hp_note(run.hp, run.max_hp)}). GOLD {run.gold}.",
             f"Current build: {run.build}" + (f" (committed on floor {run.committed_at})" if run.committed_at else ""),
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck),
             f"Potions: {run.potions_held} held, {run.potion_slots} slots: "
             + (f"you may buy at most {room}." if room else "buy none.")]
    if run.relics:
        lines.append("Relics owned: " + "; ".join(cx.relic_line(r) or r for r in run.relics))
    lines += ["", "For sale:"]
    for b in sh.wares(shop, run):
        if b.kind == "card":
            o = shop.cards[b.index]
            known = cx.card_line(o.name) if cx.card(o.name) else f"{o.name}: cost {o.cost}, {o.kind}. {o.text}"
        elif b.kind == "relic":
            known = "Relic " + (cx.relic_line(b.name) or f"{b.name}: {shop.relics[b.index].text}")
        elif b.kind == "potion":
            known = f"Potion {b.name}: {shop.potions[b.index].text}"
        else:
            known = f"{sh.REMOVAL}: removes {b.target} from the deck"
        lines.append(f"- {known} PRICE {b.price}" + ("" if b.price <= run.gold else " (too expensive)"))
    if relic:
        lines.append(f"\nOf the relics you can afford, {relic} fits this deck best.")
    lines.append("\nThe built-in rules would buy: " + (", ".join(b.name for b in rules.buys) or "nothing") + ".")
    return "\n".join(lines)


@dataclass
class ShopChoice:
    buys: list[sh.Purchase]  # in the order to buy them; empty: leave without buying
    reason: str
    source: str  # "llm" or "rules"


def _match_buys(asked: list, shop: sh.Shop, run: sh.ShopRun) -> tuple[list[sh.Purchase], list[str]]:
    """The asked purchases that can really be made, in order, and what was wrong with the others."""
    left = sh.wares(shop, run)
    gold, room = run.gold, run.potion_room
    buys, wrong = [], []
    for a in asked:
        m = difflib.get_close_matches(str(a).strip().lower(), [b.name.lower() for b in left], n=1, cutoff=0.75)
        b = next((b for b in left if m and b.name.lower() == m[0]), None)
        if b is None:
            wrong.append(f"{a} is not for sale (or listed twice)")
        elif b.price > gold:
            wrong.append(f"{b.name} costs {b.price} but only {gold} gold is left at that point")
        elif b.kind == "potion" and room <= 0:
            wrong.append(f"no potion slot to spare for {b.name}")
        else:
            left.remove(b)
            buys.append(b)
            gold -= b.price
            room -= b.kind == "potion"
    return buys, wrong


def decide_shop(shop: sh.Shop, run: sh.ShopRun) -> ShopChoice:
    """What to buy, best first. The LLM decides; the rules (shop.plan) are the fallback. With two or more
    affordable relics decide_relic says which one fits; its build answer is not used here (a relic that is
    only looked at must not decide the build)."""
    relic = None
    can_pay = [(r.name, r.text) for r in shop.relics if r.price <= run.gold and r.name not in run.relics]
    if len(can_pay) > 1:
        rc = decide_relic(can_pay, run.deck, run.floor, run.build, run.committed_at, run.hp, run.max_hp, run.relics,
                          place="shop")
        relic = can_pay[rc.pick][0] if rc.source == "llm" else None
        if llm.last["error"].startswith("no answer"):  # Ollama is down or stuck: do not wait for it twice
            rules = sh.plan(shop, run)
            return ShopChoice(rules.buys, f"rules (the LLM did not answer): {rules.why}", "rules")
    rules = sh.plan(shop, run, relic)
    if not any(b.price <= run.gold and (b.kind != "potion" or run.potion_room) for b in sh.wares(shop, run)):
        return ShopChoice([], "nothing here can be bought", "rules")
    user = shop_prompt(shop, run, rules, relic)
    for attempt in range(2):
        ans = llm.ask(SHOP_SYSTEM, user, kind=f"shop, floor {run.floor}")
        asked = ans.get("buy") if isinstance(ans, dict) else None
        if not isinstance(asked, list):
            break
        buys, wrong = _match_buys(asked, shop, run)
        if not wrong or (attempt and buys):  # after a second bad answer, what is legal in it stands
            return ShopChoice(buys, str(ans.get("reason", ""))[:200], "llm")
        user += "\n\nYour last answer cannot be bought: " + "; ".join(wrong) + ". Choose again within the gold."
    return ShopChoice(rules.buys, f"rules (the LLM gave no usable answer): {rules.why}", "rules")


def next_queued(c: Combat, queued: tuple) -> Action | None:
    """The next play of the LLM's plan, if it is still legal in this hand (else None: ask again)."""
    name, t = queued
    i = _match_card(name, c, c.energy)
    if i is None:
        return None
    e = c.hand[i].effects
    alive = [j for j, en in enumerate(c.enemies) if en.hp > 0]
    if e is not None and e.needs_target and alive:
        if t not in alive:
            t = min(alive, key=lambda j: c.enemies[j].hp)
    else:
        t = None
    return Action(i, t)
