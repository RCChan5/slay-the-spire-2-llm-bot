"""The LLM's decisions: which card to play next in a fight, and which card to take (or skip) as a reward.

The user's rules: the LLM has the final say. In fights it sees the whole hand with the real card text
(context/), the enemies' intents and known moves, and the simulator's best few orders with the damage
each would take and deal; it should avoid HP loss when attacks come, spend all energy and cards unless a
play is harmful, and is asked again after every play (a drawn or added card changes the hand). Its
answer must be legal (a card in hand, energy to pay, a living target); after two illegal answers the
simulator's choice is played.

Card picks: it stays flexible until the deck holds what a build's "Commit when" line in the overview asks for
(the user's choice, 2026-12-23; no floor forces it), then skips cards that do not serve the build, watching what the deck lacks (damage, block, AoE, draw).
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import NamedTuple

from . import context as cx
from .review import learned_rules
from . import giant, ideas, llm
from .cards import parse
from .events import QUESTS, curses_in, gives_up, hidden
from .lookahead import hand_stays, long_and_early, power_first
from .planner import BEHIND, WITHER_EVERY, Action, Plan, describe, hp_cost, plan_with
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


def rules_for(build: str, committed_at, about: str | None = None) -> list[str]:
    """The learned rules for a prompt: the committed build's own first, only general ones before that. about: the kind of
    decision (review.ABOUT)."""
    return learned_rules(committed_build(build, committed_at), about)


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


# The rules (system text), the question, the thinking and the answer share the model's window (llm.OPTIONS num_ctx).
# A question longer than this many characters goes without notes: losing the start of the question would be worse.
# (The longest seen on the Mac had 10900.)
NOTES_ROOM = 14500


def with_notes(lines: list[str], at: int, notes) -> list[str]:
    """The question's lines with the run's notes (notes.py) put in before line `at`, if there is room."""
    if not notes or sum(len(l) + 1 for l in lines) + sum(len(n) + 1 for n in notes) > NOTES_ROOM:
        return lines
    return lines[:at] + list(notes) + lines[at:]


# ---------- fights
CAREFUL_FIGHTS = ("elite", "boss")  # the fights worth longer thinking (user's choice); normal ones stay quick
FIGHT_SYSTEM = """You are playing Slay the Spire 2 as the Ironclad. Decide the order to play the cards in hand this turn.

Rules, in priority order:
1. Avoid losing HP. If enemies will attack, block enough to take as little damage as possible, unless killing an attacker this turn prevents at least as much damage as blocking would.
2. Spend all energy and play every useful card by the end of the turn. Only hold a card if playing it is harmful (for example self-damage that would leave HP unsafe, or an attack that wakes a sleeping enemy).
3. Play Powers first unless lethal or a big incoming attack needs an answer now. Play draw cards before spending energy on attacks.
4. Apply Vulnerable before attacks; finish enemies that can die.
5. Only play cards that are in the hand and whose cost fits the energy left. Unplayable cards cannot be played.
6. Trust the incoming damage and the intents read from the screen. An enemy's known moves are background only:
   do not assume an attack the screen does not show. When no damage is coming, do not block: deal damage.

The simulator lists its best orders with predicted results; use them as advice, you decide.
Reply with JSON only: {"plan": [{"card": "<card name from hand>", "target": <enemy number or 0 for none>}, ...], "reason": "<one short sentence>"}.
An empty plan means end the turn now."""


POTION_RULES = """

You also hold potions. A potion costs no energy and works once in the whole run; use it at any point of the turn by
putting {"potion": "<potion name>", "target": <enemy number or 0>} in the plan among the cards. Order matters: Strength,
energy, draw, Weak and Vulnerable potions before the cards they help. Holding a potion is allowed when using it now would
be a waste, for example block when nothing attacks."""
POTION_REASONS = {
    "emergency": "This turn would KILL you even with the best cards. Use every potion that helps you survive.",
    "elite": "This is an ELITE fight: this is what potions are for. Use one as soon as it saves HP or shortens the "
             "fight; do not end the fight with potions that would have helped.",
    "boss": "This is a BOSS fight: this is what potions are for. Use lasting ones (Strength, Powers) early. If the fight "
            "is dangerous, use everything you have before it ends.",
    "full": "The belt is FULL, so the next potion found would be lost. Spend one potion in this fight, the one that "
            "helps most here; keep the ones that are better against an elite or boss.",
}


def potion_lines(c: Combat, potions, reason: str, slots: int, held: int) -> list[str]:
    out = ["", f"Potions ({held} held, {slots} slots). {POTION_REASONS.get(reason, '')}"]
    for p in potions:
        out.append(f"- {p.name or 'potion'}: {p.text}"
                   + (" (aimed at one enemy: give the target)" if p.needs_target else "")
                   + (" (you then choose the card)" if p.opens_choice else ""))
        e = p.effects
        if e is not None and not e.draw and (e.damage or e.block or e.weak or e.vulnerable or e.strength or e.energy):
            c2, plan = plan_with(c, p.name or "potion", e)
            if any(a.card == len(c.hand) for a in plan.actions):
                out.append(f"  simulator's best turn with it: {describe(c2, plan)}")
    return out


class PotionStep(NamedTuple):
    """A potion in the LLM's plan for this turn."""
    name: str
    target: int | None  # enemy index, or None


def match_potion(name: str, potions):
    """The held potion the LLM means, or None."""
    names = [p.name for p in potions]
    m = difflib.get_close_matches(str(name), names, n=1, cutoff=0.7)
    return potions[names.index(m[0])] if m else None


def potion_target(p, c: Combat, t: int | None) -> int | None:
    """The enemy to throw it at: the one asked for if it lives, else the weakest."""
    alive = [j for j, e in enumerate(c.enemies) if e.hp > 0]
    if not p.needs_target or not alive:
        return None
    return t if t in alive else min(alive, key=lambda j: c.enemies[j].hp)


def _potion_step(step, potions, c: Combat) -> PotionStep | None:
    """The step as a potion, also when the LLM wrote the potion's name under "card"."""
    if not isinstance(step, dict) or not potions:
        return None
    name = step.get("potion")
    if not name and str(step.get("card")) not in [h.name for h in c.hand]:
        name = step.get("card")
    p = match_potion(name, potions) if name else None
    if p is None:
        return None
    try:
        t = int(step.get("target")) - 1
    except (TypeError, ValueError):
        t = None
    return PotionStep(p.name, potion_target(p, c, t))


# Powers with their own line in _enemy_lines (or its caller), and those that need no explaining
EXPLAINED = {"Slippery", "Intangible", "Asleep", "Thorns", "Vital Spark", "Skittish", "Reattach", "Hard to Kill", "Hardened Shell",
             "Steam Eruption", "Tender", "Smoggy", "Sloth", "Strength", "Dexterity", "Vulnerable", "Weak", "Frail",
             "Minion", "Slow", "Crab Rage", "Infested", "Back Attack", "Plow", "Shriek", "Ringing", "Sandpit",
             "Artifact", "Enrage", "Adaptable", "Painful Stabs", "Nemesis", "Hex", "Dampen", "Chains of Binding", "Withering Presence",
             "Constrict", "Constricts", "Illusion", "Curl Up", "Flutter", "Soar", "Escape Artist", "Burrowed", "Imbalanced",
             "Ravenous", "Galvanic", "Surprise", "Stock", "Retain Hand"}


def _example(text: str) -> str:
    return " (Its number is an example; the one beside the status counts.)" if re.search(r"\d", text) else ""


def _power_lines(e, name: str, c: Combat) -> list[str]:
    """What the enemy's powers mean: advice for those the simulator counts, the game's own text for the rest."""
    if e.hp <= 0:
        return []
    out, s = [], e.statuses
    for p in ("Plow", "Shriek"):
        if s.get(p):
            out.append(f"   {p.upper()} {s[p]}: the first time its HP falls to {s[p]} it is STUNNED at once and does not attack this turn "
                       f"({max(0, e.hp - s[p])} more damage needed). Reach that on a turn when it attacks: it saves more than block does."
                       + (" It also loses all its Strength." if p == "Plow" else "")
                       + (" Two turns later you are Vulnerable for the rest of the fight, so have Powers and block ready by then."
                          if p == "Shriek" else ""))
    if e.stunned:
        out.append("   STUNNED: it does nothing this turn. Do not block it; attack or play Powers.")
    if s.get("Minion") and any(o.hp > 0 and not o.statuses.get("Minion") for o in c.enemies):
        out.append("   MINION: it leaves the fight as soon as its leader (the enemy that is no minion) is dead. Put the damage "
                   "into the leader unless killing this one stops an attack.")
    if s.get("Slow"):
        out.append("   SLOW: each card you play this turn makes your later attacks hit it 10% harder. Play cheap cards and block "
                   "first and the biggest attack LAST.")
    if s.get("Crab Rage") and sum(o.hp > 0 for o in c.enemies) > 1:
        out.append("   CRAB RAGE: when one of the two dies, the other gains 6 Strength for good and 99 block for this turn. Wear both "
                   "down, and make the killing hit the last attack of a turn.")
    if s.get("Artifact"):
        out.append(f"   ARTIFACT {s['Artifact']}: the next {s['Artifact']} debuffs (Vulnerable, Weak, less Strength) do NOTHING to it. Do not "
                   "count on them; strip it with cheap ones if you hold several.")
    if s.get("Enrage"):
        out.append(f"   ENRAGE {s['Enrage']}: every SKILL you play gives it {s['Enrage']} Strength, for this attack and all later ones of this life. "
                   "Prefer Attacks and Powers; a Skill only if it saves clearly more HP.")
    if s.get("Adaptable"):
        out.append(f"   ADAPTABLE: killing it does not end the fight. It comes back {s['Adaptable']} more time(s) with more HP and without its "
                   "Strength or your debuffs. The kill cancels its attack: afterwards use the energy left for Powers, not for block.")
    if s.get("Painful Stabs"):
        out.append("   PAINFUL STABS: each hit that costs you HP shuffles a Wound into your discard pile, and it hits once more every "
                   "turn. Block fully where you can and end this life fast.")
    if s.get("Nemesis"):
        out.append("   NEMESIS: it is Intangible every other turn (all damage is 1 then). Keep big attacks for the turns when it is not, "
                   "and block or play Powers on the others.")
    if name == "Magi Knight":
        out.append("   MAGI KNIGHT: every third turn it throws a Magic Bomb for 35 or more; the turn before it only blocks. Kill it before "
                   "that or keep block for it. While it lives your cards are downgraded.")
    if name == "Spectral Knight":
        out.append("   SPECTRAL KNIGHT: its Hex ends when it dies.")
    if s.get("Back Attack") and sum(o.hp > 0 for o in c.enemies) > 1:
        at = None if c.facing is None else "in FRONT of you" if c.enemies[c.facing] is e else "BEHIND you"
        out.append("   BACK ATTACK: it hits 50% harder from behind. You turn to the enemy your last single-target card was aimed at "
                   "(cards that hit ALL enemies do not turn you), so aim the LAST one of the turn at the enemy with the bigger attack."
                   + (f" It is {at} now." if at else ""))
    if s.get("Surprise"):
        out.append("   SURPRISE: when it dies, a Sneaky Gremlin (attacks for 9 a turn) and a Fat Gremlin (runs away) take its place, stunned "
                   "for that turn. Killing it does not end the fight.")
    if s.get("Stock"):
        out.append(f"   STOCK {s['Stock']}: when it dies a new Axebot with more HP takes its place, {s['Stock']} more time(s). It starts by "
                   "blocking and gaining Strength, so a kill still stops this turn's attack.")
    if s.get("Constricts") and c.statuses.get("Constrict"):
        out.append(f"   CONSTRICTS YOU: {c.statuses['Constrict']} damage at the end of every turn while it lives, more each time it squeezes "
                   "again (block stops it). Kill this one first.")
    if s.get("Illusion"):
        out.append("   ILLUSION: killed, it is back next turn with full HP. Kill it only to stop its attack this turn if that is cheaper "
                   "than block; it leaves when the real enemy dies, so put the damage there.")
    if s.get("Curl Up"):
        out.append(f"   CURL UP {s['Curl Up']}: once in the fight, after the first card that hurts it, it gains {s['Curl Up']} block. Use a small "
                   "attack for that at the end of a turn, or the biggest one first.")
    if s.get("Flutter"):
        out.append(f"   FLUTTER {s['Flutter']}: Attacks deal HALF damage to it until {s['Flutter']} more hits have landed; the last one STUNS it. "
                   "Multi-hit and cheap attacks are best.")
    if s.get("Soar"):
        out.append("   SOAR: Attacks deal HALF damage to it this turn. It lands with its big attack now: block, play Powers, and attack "
                   "next turn.")
    if s.get("Escape Artist"):
        n = s["Escape Artist"]
        out.append(f"   ESCAPE ARTIST: it leaves after {n} more turn(s) with the card it stole. Killing it before that brings the card back.")
    if s.get("Burrowed"):
        out.append(f"   BURROWED: its block ({e.block}) stays from turn to turn. Taking away ALL of it STUNS it at once: no attack this turn. "
                   "If you cannot do that this turn, block, and do not waste small attacks.")
    if s.get("Imbalanced"):
        out.append("   IMBALANCED: if you block its attack COMPLETELY it is stunned next turn. Block all of it or put the energy elsewhere.")
    if s.get("Ravenous") and sum(o.hp > 0 for o in c.enemies) > 1:
        out.append(f"   RAVENOUS: when another enemy dies, this one is stunned for the turn but gains {s['Ravenous']} Strength for good. Wear "
                   "all of them down and kill them close together.")
    if s.get("Galvanic"):
        out.append(f"   GALVANIC: every POWER you play costs you {s['Galvanic']} damage (block takes it). Play block before a Power.")
    if s.get("Infested"):
        out.append(f"   INFESTED: when it dies, {s['Infested']} new enemies come out of it, stunned for that turn. Keep attacks on ALL "
                   "enemies and block for them; killing it does not end the fight.")
    m = cx.monster(name) if name != "enemy" else None
    own = [p.get("power") for p in (m or {}).get("starting_powers") or [] if isinstance(p, dict)]
    for p in dict.fromkeys([*s, *own]):
        if p not in EXPLAINED and (text := cx.power_text(p or "")):
            out.append(f"   {p}: {text}{_example(text)}")
    return out


def _my_power_lines(c: Combat) -> list[str]:
    """The same for what the enemies put on the player."""
    return [f"Your status {p}: {text}{_example(text)}" for p in c.statuses
            if p not in EXPLAINED and (text := cx.power_text(p))]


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
            out.append(f"   SLIPPERY {slip}: YOUR next {slip} hits on it deal only 1 damage each; its own attacks hit you in full. Use cheap or multi-hit "
                       "attacks first (Whirlwind, Twin Strike, Thunderclap, Pommel Strike) to use the stacks up; save "
                       "big single hits (Bash, Heavy Blade) for after. Block is still worth playing.")
        if "Intangible" in e.statuses:
            out.append("   INTANGIBLE: every hit on it deals only 1 damage this turn. Spend the energy on block, Powers and "
                       "getting rid of bad cards; keep big attacks for later.")
        asleep = e.statuses.get("Asleep", 0)
        if asleep > 1:
            out.append(f"   ASLEEP {asleep}: it does nothing for {asleep} turns unless it loses HP, which wakes it at once. Do NOT "
                       "attack it now: these turns are free for Powers and card draw. Damage that its block takes does not "
                       "wake it. Ending the turn with energy left is fine.")
        elif asleep:
            out.append("   ASLEEP 1: it wakes after this turn anyway, so attack it now with everything.")
        elif e.woken:
            out.append("   AWAKE: it slept before and no longer does. It acts like any other enemy now: block its attacks.")
        thorns = e.statuses.get("Thorns", 0)
        if thorns:
            out.append(f"   THORNS {thorns}: every hit of an Attack on it costs you {thorns} HP, the killing one too, and a "
                       "multi-hit attack pays for each hit. Attack with few big hits, or spend the turn on block and Powers.")
        spark = e.statuses.get("Vital Spark", 0)
        if spark:
            out.append(f"   VITAL SPARK {spark}: every Skill you play makes each enemy hit this turn deal {spark} more. "
                       "Against a multi-hit attack a small block card can cost more than it blocks.")
        if "Skittish" in e.statuses and e.hp > 0:
            calm = e.statuses["Skittish"]
            out.append(f"   SKITTISH: after the first card that hits it this turn it gains {calm} block. All hits of that card "
                       "count in full, so use the biggest attack or a multi-hit one first, "
                       "and spread small attacks over different enemies." if calm else
                       "   SKITTISH: it was hit this turn and has gained its block already.")
        out += _power_lines(e, name, c)
        parts = sum(o.hp > 0 for o in c.enemies)
        if e.hp > 0 and parts > 1 and ("Reattach" in e.statuses or "decimillipede" in name.lower()):
            out.append("   REATTACH: once killed, it comes back after 2 turns with 25 HP if another part is still alive. Killing "
                       "one part alone gains only its attacks of two turns. Wear all parts down evenly (attacks on ALL enemies "
                       "are best), then kill them all within two turns.")
        if e.hp > 0 and c.down and "Reattach" in e.statuses:
            when = " and ".join("after this turn" if n == 1 else f"in {n} turns" for n in sorted(c.down))
            out.append(f"   {len(c.down)} dead part(s) come back with 25 HP {when}. "
                       + ("This is the last one alive: killing it first WINS the fight." if parts == 1 else
                          "The fight is won once no part is alive."))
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
        if e.doubt:
            out.append(f"   NO NUMBER COULD BE READ, but {e.doubt}: count on this attack and block it.")
        if e.after_stun:
            vulnerable = "terror" in e.after_stun.lower()
            out.append(f"   {e.after_stun.upper()} NOW: it does not attack this turn, so do not block it. "
                       + ("From next turn on you are Vulnerable for the rest of the fight and its attacks hit for 24 to 33: "
                          if vulnerable else "") + "spend everything on damage and Powers now.")
        if e.coming and "terror" not in e.after_stun.lower():  # that one names the plain number, without Vigor and Vulnerable
            out.append(f"   its next turn after this one: {e.coming}")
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
                 build_plan: str = "", potion_info: list[str] = (), notes: list[str] = (),
                 build: str | None = None) -> str:
    """build: the committed build (its learned rules are used), None while flexible."""
    incoming = sum(e.incoming for e in c.enemies if e.hp > 0)
    lines = [f"Turn {c.turn}. HP {c.hp}/{c.max_hp}, block {c.block}, energy {c.energy}/{c.max_energy}."
             + (f" Your statuses: {', '.join(f'{k} {v}' for k, v in c.statuses.items())}." if c.statuses else ""),
             f"Incoming damage this enemy turn: {incoming} (read from the intents on screen)"
             + (f", and {c.burns} more at the end of this turn from cards in your hand or effects: block stops that too." if c.burns
                else "." if incoming else ". Nothing is attacking: spend the turn on Powers, card draw and setup; block is not needed."
                if any(e.hp > 0 and e.statuses.get("Asleep", 0) > 1 for e in c.enemies)
                else ". Nothing is attacking: spend the turn on damage, Powers and setup, not block."),
             "", "Hand:"]
    if c.double_in == 0 or c.unmovable and not c.guarded:
        lines.insert(2, "The FIRST block card you play now gives DOUBLE its block, the others do not: play the one "
                        "with the most block first.")
    if c.plays_left < 99:
        lines.insert(2, f"You can play only {c.plays_left} more card(s) this turn: choose the ones that matter most.")
    if c.skills_left < 99:
        lines.insert(2, "SMOGGY: you can play only ONE Skill each turn" + (
            ": choose the one that matters most." if c.skills_left else ", and it was played: only Attacks and Powers now."))
    pit = c.statuses.get("Sandpit", 0)
    if pit:
        lines.insert(2, f"SANDPIT {pit}: you are EATEN AND DIE when it runs out, " + (
            "at the END OF THIS TURN" if pit == 1 else f"{pit} turns from now, this one included")
            + ", whatever your HP, and nothing that revives you helps. Each Frantic Escape you play adds 1 turn and then costs 1 more. "
            + ("Play Frantic Escape NOW, before anything else, unless you can kill the boss this turn." if pit == 1 else
               "Play one while it is cheap, and never let this get down to 1 without one in hand."))
    if c.statuses.get("Chains of Binding"):
        lines.insert(2, "CHAINS OF BINDING: only ONE of the cards marked BOUND can be played each turn"
                     + (", and it was played: only the others now." if c.bound_used else ". Choose the best of them; cards drawn later are free."))
    if c.statuses.get("Hex"):
        lines.insert(2, "HEX: every card left in your hand at the end of the turn is EXHAUSTED, gone for this fight. Spend all energy, and "
                        "leave the weakest cards for last. It ends when the Spectral Knight dies.")
    if c.wither:
        left = WITHER_EVERY - c.withered
        lines.insert(2, f"WITHERING PRESENCE: every 6 cards played, over turns too, put a Wither in your hand ({c.wither} damage at the end of "
                        f"the turn). {left} more card(s) bring the next one: stop before that unless the card is worth it.")
    if c.gas:
        lines.insert(2, f"GAS BOMB: one that you cannot target explodes for {c.gas} at the end of this turn, on top of the attacks. "
                        "Block stops it, and so does killing the Living Fog.")
    if hand_stays(c):
        lines.insert(2, "RETAIN: the cards left in your hand stay there for the next turn. Do not play block you do not need now: keep it for "
                        "the next attack. With 10 cards in hand you draw nothing.")
    if c.statuses.get("Ringing"):
        lines.insert(2, "RINGING: you can play only ONE card this turn. Choose the single best one, whatever it costs.")
    if c.tender:
        lines.insert(2, "TENDER: each card you play lowers your Strength and Dexterity by 1 until the end of the turn. The first "
                        "card counts in full, the second gives 1 less damage per hit and 1 less block, the third 2 less. Play "
                        "the block or the multi-hit attack that matters most FIRST, and leave out cheap cards that add little.")
    for card in c.hand:
        line = cx.card_line(card.name)
        if cx.card(card.name) is None and card.effects is not None and card.effects.text:
            line = f"{card.name}: (not in the card list; its text read on screen) {card.effects.text}"
        line += shown_now(card) + (" (BOUND)" if card.bound else "")
        if card.x_cost:
            line += " (X cost: spends ALL energy left; its effect repeats once per energy spent)"
        e = card.effects
        if e is not None and (e.end_loss or e.end_hurt or e.loss_per_card):
            line += (" (HURTS YOU at the end of the turn while in hand" + (f", {e.end_hurt} damage now" if e.end_hurt else "")
                     + (f"; playing it for {card.cost} energy gets rid of it" if card.cost is not None else "") + ")")
        if e is not None and e.self_loss:
            line += (f" (COSTS {e.self_loss} HP each time: it would KILL you now, never play it)" if e.self_loss >= c.hp else
                     f" (COSTS {e.self_loss} HP each time: only for a kill or a block that saves more HP than that)")
        if e is not None and e.condition:
            line += f" (only playable if {e.condition})"
        lines.append(f"- {line}" + (f" (cost read on screen: {card.cost})" if card.cost is not None else ""))
    if new_cards:
        lines.append(f"Just drawn (new since your last plan): {', '.join(new_cards)}. Re-plan the order with them.")
    lines += _my_power_lines(c)
    lines += ["", "Enemies:"] + _enemy_lines(c, names)
    lines += potion_info
    same = []  # what stays the same for the whole fight
    if relics:
        same += ["", "Relics: " + "; ".join(cx.relic_line(r) or r for r in relics)]
    if build_plan:
        same += ["", "The deck's build, how to play it in fights:", build_plan]
    rules = learned_rules(build, "fight", names)
    if rules:
        same += ["", "Rules learned from past runs (follow them):"] + [f"- {r}" for r in rules]
    # Ollama keeps a question only as far as the next one begins with the same words.
    lines = same[1:] + [""] * bool(same) + lines if ideas.on("order") else lines + same
    at = len(lines)
    back = sum(e.hp > 0 and ("Reattach" in e.statuses or "decimillipede" in n.lower()) for e, n in zip(c.enemies, names))
    for p in options if incoming else []:
        d = describe(c, p)
        m = re.search(r"kill (\d+), take (\d+) of", d)
        if m and int(m.group(1)) < back:  # a part killed alone comes back with 25 HP: the simulator weighs that better (run 10 of 2026-12-30)
            continue
        if m and int(m.group(1)) > 0 and int(m.group(2)) < incoming:
            lines += ["", f"A kill this turn stops attacks: '{d}' takes {m.group(2)} instead of {incoming}. "
                          "Prefer the kill over blocking (rule 1)."]
            break
    if any(p.ahead for p in options):
        lines += ["", "Simulator's orders. It played each one on for the next turns against these enemies; the first one "
                      "cost the least HP in the end, also where it takes a little more damage now:"]
    else:
        lines += ["", "Simulator's best orders:"]
    shown = list(options[:4])
    powers = [p for p in options if any(c.hand[a.card].effects and c.hand[a.card].effects.kind == "Power" for a in p.actions)]
    if powers and long_and_early(c) and not any(p is q for p in powers for q in shown):
        shown.append(powers[0])  # the user's rule is about Powers: Demon Form was compared, but its price was not shown (runs 8 and 11)
    for k, p in enumerate(shown, 1):
        lines.append(f"{k}. {describe(c, p)}" + (f": {p.ahead}" if p.ahead else ""))
    return "\n".join(with_notes(lines, at, notes))


@dataclass
class FightChoice:
    action: Action | None  # None: end the turn
    reason: str
    source: str  # "llm" or "simulator"
    # The LLM's later plays this turn: (card name, target 0-based or None) or PotionStep
    rest: list = field(default_factory=list)
    potion: PotionStep | None = None  # use this potion now (action is None then, but the turn does not end)
    tries: list[dict] = field(default_factory=list)  # every question asked for it, for the log (_try)

    @property
    def ran_out(self) -> bool:
        """Whether a question got no answer in time."""
        return any(t["error"].startswith("no answer") for t in self.tries)


def _match_card(name: str, c: Combat, energy: int) -> int | None:
    if not c.plays_left:
        return None  # Sloth, or Velvet Choker
    names = [h.name for h in c.hand]
    if name in names:
        i = names.index(name)
    else:
        m = difflib.get_close_matches(name, names, n=1, cutoff=0.7)
        if not m:
            return None
        i = names.index(m[0])
    if c.hand[i].bound and c.bound_used:  # another copy may be free
        i = next((j for j, h in enumerate(c.hand) if h.name == c.hand[i].name and not h.bound), None)
        if i is None:
            return None
    card = c.hand[i]
    e = card.effects or parse("", "")
    if e.kind == "Skill" and not c.skills_left:
        return None
    if card.x_cost:
        return None if e.unplayable or energy < 1 else i
    removes_pain = (e.end_loss or e.end_hurt or e.loss_per_card) and card.cost is not None
    if (e.unplayable and not removes_pain) or (card.cost if card.cost is not None else 99) > energy:
        return None
    return i


def _rest(plan, potions=(), c: Combat | None = None) -> list:
    out = []
    for step in plan[1:]:
        potion = _potion_step(step, potions, c) if potions else None
        if potion is not None:
            out.append(potion)
        elif isinstance(step, dict) and step.get("card"):
            try:
                t = int(step.get("target")) - 1
            except (TypeError, ValueError):
                t = None
            out.append((str(step["card"]), t))
    return out


def _eaten(c: Combat, plan: list, fallback: Plan) -> str:
    """The Frantic Escape that a plan leaves out on the last turn before the player is eaten, "" if there is no need. The
    simulator knows whether the boss dies first."""
    if c.statuses.get("Sandpit") != 1 or not fallback.actions:
        return ""
    way_out = next((c.hand[a.card] for a in fallback.actions if c.hand[a.card].effects and c.hand[a.card].effects.escape), None)
    if way_out is None or any(isinstance(s, dict) and str(s.get("card")) == way_out.name for s in plan):
        return ""
    return way_out.name


def _wrong_way(c: Combat, plan: list, fallback: Plan) -> str:
    """Back Attack: what to say about a plan whose last aimed card leaves the bigger attack behind the player, "" if there
    is nothing to say. The simulator's own best turn may do so for a reason (a kill, block that is worth more)."""
    pair = [i for i, e in enumerate(c.enemies) if e.hp > 0 and "Back Attack" in e.statuses]
    if len(pair) < 2:
        return ""
    front = {i: c.enemies[i].incoming / (BEHIND if c.facing not in (None, i) else 1) for i in pair}
    big, small = sorted(pair, key=lambda i: -front[i])[:2]
    aims = []
    for s in plan:
        i = _match_card(str(s.get("card", "")), c, 99) if isinstance(s, dict) and s.get("card") else None
        if i is not None and c.hand[i].effects and c.hand[i].effects.needs_target:
            try:
                aims.append(int(s.get("target") or 0) - 1)
            except (TypeError, ValueError):
                pass
    ours = [a.target for a in fallback.actions if a.target is not None]
    if not aims or aims[-1] != small or front[big] - front[small] < 4 or not ours or ours[-1] != big:
        return ""
    return (f"\n\nThe last card aimed at an enemy goes to enemy {small + 1}, so enemy {big + 1}, with the bigger attack, hits you "
            f"from BEHIND for 50% more. Choose again: the same cards if you like, but aim the LAST one at enemy {big + 1}.")


def _power_left_out(c: Combat, plan: list, fallback: Plan) -> str:
    """The user's rule: early in a long fight, with the energy for it and enough block, a Power comes first. What to say
    about a plan without one where the simulator's best turn plays it, "" if there is nothing to say."""
    if not power_first(c, fallback, [fallback]):
        return ""
    ours = [c.hand[a.card].name for a in fallback.actions if c.hand[a.card].effects.kind == "Power"]
    named = [_match_card(str(s["card"]), c, 99) for s in plan if isinstance(s, dict) and s.get("card")]
    if any(i is not None and c.hand[i].effects and c.hand[i].effects.kind == "Power" for i in named):
        return ""
    return (f"\n\nYour plan leaves out {ours[0]}. This fight will be long, and a Power pays off every turn from now on. The "
            f"simulator's best turn plays it ({fallback.why}). Choose again, with {ours[0]} unless it would cost much HP now.")


def _too_dear(c: Combat, plan: list, fallback: Plan) -> str:
    """What to say about a plan that costs more than the energy, "" if it can be paid for. Its last cards would not be played: on
    2026-12-29 (floor 21) Dark Embrace and Pillage took all 3 energy, and the Defend that was to block 15 was never paid for."""
    at = [_match_card(str(s["card"]), c, 99) for s in plan if isinstance(s, dict) and s.get("card")]
    cards = [c.hand[i] for i in at if i is not None]
    if c.relics.kill_energy or any(isinstance(s, dict) and s.get("potion") for s in plan):
        return ""  # Gremlin Horn, or a potion that may give energy
    if any(h.x_cost or h.cost is None or not h.effects or h.effects.energy or h.effects.attack_energy or h.effects.next_free
           or re.search(r"\bfree\b|\bcosts? (0|less)\b|\benergy\b", h.effects.text, re.I) for h in cards):
        return ""
    total = sum(h.cost for h in cards)
    if total <= c.energy:
        return ""
    best = ", ".join(c.hand[a.card].name for a in fallback.actions)
    return (f"\n\nYour plan costs {' + '.join(str(h.cost) for h in cards)} = {total} energy ({', '.join(h.name for h in cards)}), "
            f"but you have {c.energy}: its last cards would not be played." + (f" The simulator's best turn is: {best}." if best else "")
            + " Choose again, only cards you can pay for together, and count the block without the ones you leave out.")


def _wasted_block(c: Combat, e) -> bool:
    """A card that only gives block, played when no damage is coming and an attack could be played instead."""
    if e is None or not e.block or c.coming > 0:  # three Infections in hand are damage too (run 24 died by 1 HP)
        return False
    if e.damage or e.draw or e.energy or e.strength or e.vulnerable or e.weak or e.upgrades_hand or e.exhaust:
        return False
    return any(h.effects is not None and h.effects.damage and not h.effects.unplayable
               and (h.cost if h.cost is not None else 99) <= c.energy for h in c.hand)


TRUST_LEAD = 3.0  # HP over the next turns
TRUST_TRIES = 12  # of lookahead.SAMPLES


def simulator_sure(c: Combat, options: list[Plan], potions=()) -> bool:
    """Whether the simulator's first plan is so clearly the best that Qwen4 need not be asked (switch "trust", off until
    tools/ideasbench and the logs show that nothing is lost). Never with potions to decide on or a card it does not know."""
    best = options[0] if options else None
    return (best is not None and bool(best.actions) and best.lead is not None and best.lead >= TRUST_LEAD
            and best.tries >= TRUST_TRIES and not potions and all(h.effects and h.effects.known for h in c.hand))


def simulator_choice(c: Combat, plan: Plan, reason: str) -> FightChoice:
    """The simulator's whole plan as the choice."""
    return FightChoice(plan.actions[0] if plan.actions else None, reason, "simulator",
                       [(c.hand[s.card].name, s.target) for s in plan.actions[1:]])


def compared(c: Combat, options: list[Plan], ch: FightChoice) -> dict:
    """For the log: the simulator's first plan beside Qwen4's. same: the same cards at the same targets, in any order;
    behind: HP Qwen4's plan costs more by the simulator's count, if the simulator had that plan too."""
    def key(steps):
        return sorted((n.rstrip("+"), -1 if t is None else t) for n, t in steps)

    def cards(p):
        return [(c.hand[a.card].name, a.target) for a in p.actions]
    aimed = {h.name.rstrip("+") for h in c.hand if h.effects and h.effects.needs_target}
    said = ([] if ch.action is None else [(c.hand[ch.action.card].name, ch.action.target)]) + [
        (s[0], s[1] if s[0].rstrip("+") in aimed else None) for s in ch.rest if not isinstance(s, PotionStep)]
    keys = [key(cards(p)) for p in options]
    if not keys:
        return {}
    at = next((p for p, k in zip(options, keys) if k == key(said)), None)
    return {"sim": describe(c, options[0]), "same": keys[0] == key(said), "lead": options[0].lead, "tries": options[0].tries,
            "behind": None if at is None else at.behind, "potion": ch.potion is not None}


DANGER = 15  # HP left after this turn


def quick_fight(c: Combat, plan: Plan, room: str) -> bool:
    """Whether this fight question is asked without thinking: always with the switch "quick"; with "quickeasy" not in elite
    and boss fights, and not when the simulator's best turn leaves few HP. Only "quickeasy" is on."""
    return ideas.on("quick") or (ideas.on("quickeasy") and room not in CAREFUL_FIGHTS and c.hp - hp_cost(plan) > DANGER)


LONG = 15.0  # seconds: after an answer that took longer, the question is not thought about again


def _try(quick: bool, refused: str) -> dict:
    """The question just asked, for the log. refused: why its answer is not played, "" if it is."""
    return {"seconds": round(llm.last["seconds"], 2), "wrote": llm.last["wrote"], "prompt_tokens": llm.last["tokens"], "quick": quick,
            "error": llm.last["error"], "refused": " ".join(refused.split())[:120]}


def decide_fight(c: Combat, options: list[Plan], names: list[str], relics: list[str], fallback: Plan,
                 new_cards: list[str] = (), build_plan: str = "", potions=(), reason: str = "", slots: int = 3,
                 held: int = 0, nudge: bool = False, notes=(), build: str | None = None,
                 room: str = "normal", tired: bool = False) -> FightChoice:
    """potions: the ones that may be used now, with the reason (potions.spend_reason); nudge: ask once more if
    the plan uses none of them; room: "normal", "elite" or "boss"; tired: a question of this turn ran out of
    time, so nothing more is thought about."""
    tries: list[dict] = []

    def done(choice: FightChoice) -> FightChoice:
        choice.tries = tries
        return choice
    info = potion_lines(c, potions, reason, slots, held or len(potions)) if potions else []
    system = FIGHT_SYSTEM + (POTION_RULES if potions else "")
    user = fight_prompt(c, options, names, relics, new_cards, build_plan, info, notes, build)
    kept: FightChoice | None = None  # a legal answer without a potion, while asking about potions once more
    attempts = 2
    attempt = 0
    kind = ("" if room == "normal" else room + " ") + f"fight, turn {c.turn}" + (", new cards" if new_cards else "")
    careful = "fight" in llm.CAREFUL_FOR and room in CAREFUL_FIGHTS and not tired
    quick = tired or not careful and quick_fight(c, fallback, room)
    while attempt < attempts:
        ans = llm.ask(system, user, kind=kind, careful=careful, **({"quick": True} if quick else {}))
        ch, objection = _fight_answer(c, ans, fallback, attempt, potions)
        tries.append(_try(quick, objection if ch is None else ""))
        # Asked again, because the first answer was not good: with a little thinking, unless that took long already
        # (run 23: 34 s, refused, and 39 s more).
        quick = tired or llm.last["seconds"] > LONG
        careful = careful and not quick and not llm.last["gave_up"]  # it ran out of time once: no second long wait this turn
        attempt += 1
        if ch is None and not objection:
            break  # no usable JSON
        if ch is not None and potions and nudge and ch.potion is None and not any(
                isinstance(s, PotionStep) for s in ch.rest):
            nudge = False
            kept = ch
            attempts, attempt = 1, 0  # one more question; the plan above stands if it is not answered well
            user += ("\n\nYour plan uses no potion. " + POTION_REASONS.get(reason, "") + " Look again at: "
                     + ", ".join(p.name or "potion" for p in potions)
                     + ". Give the whole plan again, with a potion if one helps now; the same plan stands if none does.")
            continue
        if ch is not None:
            return done(ch)
        user += objection
    if kept is not None:
        return done(kept)
    # The whole plan of the simulator, not only its first card: each card asked again, and could wait for the limit again.
    return done(simulator_choice(c, fallback, "simulator (the LLM gave no legal play)"))


def _fight_answer(c: Combat, ans, fallback: Plan, attempt: int, potions) -> tuple[FightChoice | None, str]:
    """The LLM's answer as a choice, or None with what to tell it before asking again ("" when it gave no JSON)."""
    if not isinstance(ans, dict):
        return None, ""
    plan = ans.get("plan")
    reason = str(ans.get("reason", ""))[:200]
    if plan == [] or plan is None:
        playable = [h.name for h in c.hand if _match_card(h.name, c, c.energy) is not None]
        if attempt == 0 and c.energy > 0 and playable and fallback.actions:
            # Seen live: "end turn" with 1 energy and a Strike in hand, which the simulator wanted to play.
            # Ask once more, saying what is left; the second answer stands (the LLM has the final say).
            return None, (f"\n\nYou chose to end the turn with {c.energy} energy left, but these cards can still be "
                          f"played: {', '.join(dict.fromkeys(playable))}. The simulator would play "
                          f"{c.hand[fallback.actions[0].card].name}. Use all energy unless a card is harmful. "
                          "Choose again.")
        return FightChoice(None, reason or "end turn", "llm"), ""
    if isinstance(plan, list):  # a potion that is not held (or not offered now): the rest of the plan still counts
        plan = [s for s in plan if not (isinstance(s, dict) and s.get("potion") and not s.get("card")
                                        and _potion_step(s, potions, c) is None)] or plan
    first = plan[0] if isinstance(plan, list) and plan else None
    potion = _potion_step(first, potions, c)
    if potion is not None:
        return FightChoice(None, reason, "llm", _rest(plan, potions, c), potion), ""
    if isinstance(first, dict):
        i = _match_card(str(first.get("card", "")), c, c.energy)
        if i is not None:
            e = c.hand[i].effects
            if attempt == 0 and (way_out := _eaten(c, plan, fallback)):
                return None, (f"\n\nWith this plan you are EATEN by the Sandpit at the end of this turn and lose the run. "
                              f"Choose again and start with {way_out}.")
            if attempt == 0 and (turn := _wrong_way(c, plan, fallback)):
                return None, turn
            if attempt == 0 and (power := _power_left_out(c, plan, fallback)):
                return None, power
            if attempt == 0 and (dear := _too_dear(c, plan, fallback)):
                return None, dear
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
                return None, (f"\n\nYour plan starts with {c.hand[i].name}, a block card, but no damage is coming this "
                              "turn: block is wasted. Choose again: attacks, Powers or setup first.")
            return FightChoice(Action(i, t), reason, "llm", _rest(plan, potions, c)), ""
    return None, ("\n\nYour last answer was not a legal play (card not in hand, too expensive, or unplayable). "
                  "Choose again from the hand above.")


# ---------- card rewards
PICK_SYSTEM = """You choose card rewards in Slay the Spire 2 as the Ironclad, following the play guide below.

Decide which build the deck is going for (one of the builds listed below the guide), using the guide's build rules. Commit to a build only once the deck, with the card you pick now, holds what that build's "Commit when" line in the guide asks for. Until then answer "flexible", whatever the floor: one piece of a build is not enough, and no floor forces a choice (only the guide's own rule for a deck that meets no line by the middle of Act 2 does). While flexible, take the card that fills a gap (front-loaded damage, AoE, block), works with the cards and relics already there, or starts a build and is good on its own. Once committed, stick with it: from then on take only cards that serve that build or fill a real gap the deck shows (damage, block, AoE, draw), and skip everything else. Skipping is often right: every extra card makes the deck slower. Never take D or F tier cards unless they are core to the current build.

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


WIN_RATE_HINT = ("(Win rates come from real players' runs that held the card, all builds mixed. They say more than a tier when two "
                 "cards fit the deck equally well; the build and what the deck lacks still come first.)")


def win_rate_note(name: str) -> str:
    r = cx.win_rate(name)
    return f" [real runs with it: {r[0]:.0f}% won, middle card {r[1]:.0f}%]" if r else ""


def offer_line(o) -> str:
    """A card on offer, in one line. A card the list does not have (new in the game) is shown as the screen shows it."""
    text = " ".join(str(getattr(o, "text", "") or "").split())
    if not cx.is_new(o.name, text):
        return cx.card_line(o.name)
    cost = getattr(o, "cost", None)
    return (f"{o.name}: cost {'not read' if cost is None else cost}, {getattr(o, 'kind', '') or '?'}. "
            f"{text or '(text not read)'} [new card, not rated]")


NEW_CARD_HINT = ("(A new card has no rating, which says nothing against it. Judge it by its text as read on screen: what it does for its "
                 "cost, whether it serves the current build and works with the cards in the deck, and whether it fills a gap.)")


def block_build_note(offers, deck, build: str, committed_at: int | None) -> str:
    """Barricade was offered twice in 16 runs and declined twice, and Body Slam was always judged alone (D tier): what the
    two are worth for this deck. "" if neither matters now."""
    if committed_at and "barricade" not in build.lower():
        return ""
    names, held = {o.name.rstrip("+") for o in offers}, {d.name.rstrip("+") for d in deck.cards}
    if "Barricade" in names:
        n = sum(parse(d.text, d.kind).block > 0 and d.name.rstrip("+") != "Defend" for d in deck.cards)
        return (f"(Barricade is what the block build starts from, and it is rarely offered. The deck has {n} block cards besides "
                "Defend" + ("; that is enough of a start: take it unless another card is clearly better.)" if n >= 3 else ".)"))
    if "Body Slam" in names and "Barricade" in held:
        return "(The deck has Barricade: Body Slam hits for all the block kept from turn to turn. A key card here, whatever its tier.)"
    return ""


def act_over(floor: int) -> str:
    """At the reward of an act's boss: Offering was refused at 20 HP "before the Matriarch", who was dead (2026-12-30)."""
    if floor not in (17, 33):
        return ""
    return (f" The boss of act {1 if floor == 17 else 2} is already beaten, and the next act begins with healing: choose for the "
            "whole next act, not by the HP left now.")


def pick_prompt(offers, deck, floor: int, build: str, committed_at: int | None, can_skip: bool, hp: int, max_hp: int,
                relics: list[str] = (), notes: list[str] = ()) -> str:
    guide = guide_for(build, committed_at, deck)
    names = ", ".join(sorted(d.name for d in deck.cards))
    rules = rules_for(build, committed_at, "cards")
    if rules:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in rules)
    lines = [guide, "", f"Floor {floor}. HP {hp}/{max_hp}." + act_over(floor),
             f"Current build: {build}" + (f" (committed on floor {committed_at}; stick to it)" if committed_at
                                          and build_pieces(build, deck) > 0 else
                                          " (committed, but the deck has no card of it: you may change it)"
                                          if committed_at else ""),
             f"Deck: {names}", "Deck summary: " + deck_stats(deck),
             "Builds and progress (key cards / good cards in the deck): "
             + ", ".join(f"{b} {build_pieces(b, deck)}/{good_pieces(b, deck)}" for b in builds()[:-1])]
    if relics:
        lines.append("Relics: " + "; ".join(cx.relic_line(r) or r for r in relics))
    at = len(lines)
    lines += ["", "Offered cards:"]
    rates = ideas.on("winrates")
    for o in offers:
        lines.append(f"- {offer_line(o)}" + (win_rate_note(o.name) if rates else ""))
    if any(cx.is_new(o.name, getattr(o, "text", "") or "") for o in offers):
        lines.append(NEW_CARD_HINT)
    if rates and any(cx.win_rate(o.name) for o in offers):
        lines.append(WIN_RATE_HINT)
    if note := block_build_note(offers, deck, build, committed_at):
        lines.append(note)
    if not can_skip:
        lines.append("\nThis offer cannot be skipped: you must pick one card.")
    return "\n".join(with_notes(lines, at, notes))


@dataclass
class PickChoice:
    pick: int | None  # index into offers, None = skip
    build: str
    reason: str
    source: str


def decide_pick(offers, deck, floor: int, build: str, committed_at: int | None, can_skip: bool, hp: int,
                max_hp: int, fallback_pick: int | None, relics: list[str] = (),
                notes: list[str] = ()) -> PickChoice:
    ans = llm.ask(PICK_SYSTEM, pick_prompt(offers, deck, floor, build, committed_at, can_skip, hp, max_hp, relics,
                                             notes),
                  kind=f"card pick, floor {floor}", careful="pick" in llm.CAREFUL_FOR)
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


# Cards the Knowledge Demon offers to choose from. Their numbers grow in the fight: the screen is right, not the card list.
FOE_CURSES = {"Mind Rot", "Sloth", "Disintegration", "Waste Away"}


def decide_pile_pick(prompt: str, cards: list[str], c: Combat, names: list[str], fallback: int,
                     texts: dict[str, str] | None = None, notes: list[str] = ()) -> tuple[int, str, str]:
    """texts: what the screen says of cards that are not in the card list."""
    incoming = sum(e.incoming for e in c.enemies if e.hp > 0)
    lines = [f"Prompt: {prompt}", f"HP {c.hp}/{c.max_hp}, incoming damage this enemy turn: {incoming}.", "",
             "Enemies:"] + _enemy_lines(c, names)
    at = len(lines)
    lines += ["", "Cards to choose from:"]
    lines += [f"- {cx.card_line(n)}" if n not in (texts or {}) or cx.card(n) and n not in FOE_CURSES else f"- {n}: {texts[n]}"
              for n in cards]
    ans = llm.ask(PILE_SYSTEM, "\n".join(with_notes(lines, at, notes)), kind="pile pick")
    if isinstance(ans, dict):
        m = difflib.get_close_matches(str(ans.get("pick", "")).strip(), cards, n=1, cutoff=0.5)
        if m:
            return cards.index(m[0]), str(ans.get("reason", ""))[:200], "llm"
    return fallback, "the highest-rated card (the LLM gave no usable answer)", "rules"


# ---------- a potion reward with a full belt
SWAP_SYSTEM = """You manage the potion belt in Slay the Spire 2 for a bot playing the Ironclad. The belt is full and a new
potion is offered. Throw out the weakest potion held if the new one is better, or leave the new one. Potions are spent on
elites and bosses: prefer big damage, Strength, strong block or healing, and free Powers over small effects. Thrown out
is gone for good, so keep the belt if they are about equal.

Reply with JSON only: {"throw_out": "<exact name of the held potion>" or "none", "reason": "<one short sentence>"}."""


def decide_swap(new, held: list, hp: int, max_hp: int, floor: int, build: str, fallback: int | None,
                notes: list[str] = ()) -> tuple[int | None, str, str]:
    """Which held potion (index) to throw out for the new one; None: leave the new one."""
    lines = [f"Floor {floor}. HP {hp}/{max_hp}. Build: {build}.", "", f"New potion: {new.name}: {new.text}", "", "Held:"]
    lines += [f"- {p.name}: {p.text or '(text not read)'}" for p in held]
    ans = llm.ask(SWAP_SYSTEM, "\n".join(with_notes(lines, 1, notes)), kind="potion swap")
    if isinstance(ans, dict) and ans.get("throw_out"):
        reason = str(ans.get("reason", ""))[:200]
        if str(ans["throw_out"]).strip().lower() == "none":
            return None, reason, "llm"
        p = match_potion(ans["throw_out"], held)
        if p is not None:
            return held.index(p), reason, "llm"
    return fallback, "the rules' choice (the LLM gave no usable answer)", "rules"


# ---------- a card from the deck for an effect (Enchant, Transform, ...)
DECK_SELECT_SYSTEM = """In Slay the Spire 2 (playing the Ironclad), an effect asks to choose a card from the deck. Read the
prompt and what the effect does, and pick the card it helps most: for an enchantment that adds damage, the attack
played most often or that hits several times; for a transform, the weakest card (a Strike or Defend); for a duplicate,
the best card for the build. Never pick a curse for a buff.

Reply with JSON only: {"pick": "<exact card name>", "reason": "<one short sentence>"}."""


def decide_deck_select(prompt: str, effect: str, cards: list[str], deck, build: str, fallback: int,
                       notes: list[str] = ()) -> tuple[int, str, str]:
    lines = [f"Prompt: {prompt}", f"What it does: {effect or '(not shown)'}", f"Build: {build}.",
             "Deck summary: " + deck_stats(deck)]
    at = len(lines)
    lines += ["", "Cards to choose from:"]
    lines += [f"- {cx.card_line(n)}" for n in dict.fromkeys(cards)]
    ans = llm.ask(DECK_SELECT_SYSTEM, "\n".join(with_notes(lines, at, notes)), kind="deck select")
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
                 hp: int, max_hp: int, gold: int, notes: list[str] = (), committed_at: int | None = None) -> str:
    lines = [f"Event: {title}", f"Story: {story or '(no text read)'}", "",
             f"Floor {floor}. HP {hp}/{max_hp} ({hp_note(hp, max_hp)}), gold {gold}. Build: {build}.",
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck)]
    rules = rules_for(build, committed_at, "event")
    if rules:
        lines += ["", "Rules learned from past runs:"] + [f"- {r}" for r in rules]
    at = len(lines)
    lines += ["", "Options:"]
    for k, (t, txt) in enumerate(options, 1):
        lost = gives_up(txt, [d.name for d in deck.cards])
        lines.append(f"{k}. {t}: {txt}" + (f" (COST: the deck loses {', '.join(lost)}, which is no Strike or Defend)" if lost else ""))
    if note := hidden(title):
        lines += ["", f"Known about this event: {note}"]
    for name in [q for q in QUESTS if any(q in txt for _, txt in options)]:
        lines.append(f"{name} is a card for the deck, no relic: it cannot be played and takes the place of another card when drawn. "
                     + " ".join(((cx.card(name) or {}).get("text") or "").split()))
    for name in dict.fromkeys(n for t, txt in options for n in curses_in(f"{t}: {txt}")):
        cost = (cx.card(name) or {}).get("cost")
        lines.append(f"The curse {name}" + (f" (costs {cost} energy to play)" if isinstance(cost, int) and cost >= 0 else "") + ": " + (((cx.card(name) or {}).get("text") or "").replace("\n", " ")
                                             or "does nothing, but takes the place of a good card when drawn."))
    return "\n".join(with_notes(lines, at, notes))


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
                 hp: int, max_hp: int, gold: int, fallback: int, notes: list[str] = (),
                 committed_at: int | None = None) -> EventChoice:
    user = event_prompt(title, story, options, deck, floor, build, hp, max_hp, gold, notes, committed_at)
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
            lost = gives_up(options[k - 1][1], [d.name for d in deck.cards])
            if attempt == 0 and lost and len(options) > 1:
                user += (f"\n\nYou chose '{options[k - 1][0]}'. It takes {', '.join(lost)} out of the deck for good. That is a "
                         "loss, not a removal of a weak card. Choose it again only if what it gives is worth more to this build.")
                continue
            return EventChoice(k - 1, str(ans.get("reason", ""))[:200], "llm")
    return EventChoice(fallback, "rules (the LLM gave no usable answer)", "rules")


# ---------- treasure relics
RELIC_SYSTEM = """You choose a relic from a treasure chest in Slay the Spire 2 for a bot playing the Ironclad, following
the play guide below. Pick the relic that helps this deck most: first what serves the build it is going for, then
what fixes the deck's gaps (damage, block, AoE, draw, energy), then general power.

The build: if the deck is not committed yet ("flexible"), a relic that strongly favours one build (for example a
relic that rewards Exhausting, losing HP, gaining Strength, or keeping Block) pulls toward it, but name that build only
if the deck with this relic holds what its "Commit when" line in the guide asks for. Otherwise answer "flexible". A
committed build never changes.

Reply with JSON only: {"pick": "<exact relic name>", "build": "<one of the builds named in the guide, or flexible>", "reason": "<one short sentence>"}."""


def relic_prompt(relics: list[tuple[str, str]], deck, floor: int, build: str, committed_at: int | None,
                 hp: int, max_hp: int, owned: list[str] = (), place: str = "chest", notes: list[str] = ()) -> str:
    guide = guide_for(build, committed_at, deck)
    rules = rules_for(build, committed_at, "event")
    if rules:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in rules)
    lines = [guide, "", f"Floor {floor}. HP {hp}/{max_hp}.",
             f"Current build: {build}" + (f" (committed on floor {committed_at}; it stays)" if committed_at else ""),
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck),
             *(["", "Relics already owned: " + ", ".join(owned)] if owned else [])]
    at = len(lines)
    lines += ["", f"Relics in the {place}:"]
    for name, text in relics:
        known = cx.relic_line(name)
        lines.append(f"- {known or name + ': ' + text}")
    if len(relics) == 1:
        lines.append("\nThere is only this relic: take it, and say which build it points to.")
    return "\n".join(with_notes(lines, at, notes))


@dataclass
class RelicChoice:
    pick: int
    build: str
    reason: str
    source: str


def decide_relic(relics: list[tuple[str, str]], deck, floor: int, build: str, committed_at: int | None,
                 hp: int, max_hp: int, owned: list[str] = (), place: str = "chest",
                 notes: list[str] = ()) -> RelicChoice:
    """place: "chest" (treasure room) or "shop"."""
    system = RELIC_SYSTEM if place == "chest" else RELIC_SYSTEM.replace("a treasure chest", f"a {place}")
    ans = llm.ask(system, relic_prompt(relics, deck, floor, build, committed_at, hp, max_hp, owned, place, notes),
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


# ---------- campfires (whether to rest is the player's 75% rule, campfire.should_rest)
SMITH_SYSTEM = """You upgrade one card at a campfire in Slay the Spire 2 for a bot playing the Ironclad. The upgrade
lasts for the rest of the run.

Take the card whose upgrade wins the next hard fights: one that is drawn and played often, a key card of the build, or
good block. Compare what each upgrade really adds. Not Strike or Defend while there is a better one.

Reply with JSON only: {"card": "<exact card name>", "reason": "<one short sentence>"}."""


def smith_prompt(cards: list[str], deck, floor: int, build: str, committed_at: int | None, hp: int, max_hp: int,
                 ahead: list[str], notes: list[str] = ()) -> str:
    """cards: the names that can be upgraded, the rules' favourite first. ahead: the kinds of the planned rooms."""
    b = committed_build(build, committed_at)
    guide = (cx.build_guide(b) if b else "") or ""
    rules = rules_for(build, committed_at, "campfire")
    if rules:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in rules)
    lines = [guide, "", f"Floor {floor}. HP {hp}/{max_hp}.", f"Current build: {build}",
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck),
             "Rooms ahead on the planned route: " + (", ".join(ahead) if ahead else "not known") + "."]
    at = len(lines)
    lines += ["", "Cards that can be upgraded, now and after:"]
    for n in cards:
        lines.append(f"- {cx.card_line(n)}\n  after: {cx.card_line(n + '+')}")
    return "\n".join(with_notes(lines, at, notes))


def decide_upgrade(cards: list[str], deck, floor: int, build: str, committed_at: int | None, hp: int, max_hp: int,
                   ahead: list[str], notes: list[str] = ()) -> tuple[str | None, str]:
    """(the card to upgrade, why). None: no usable answer, the rules decide."""
    ans = llm.ask(SMITH_SYSTEM, smith_prompt(cards, deck, floor, build, committed_at, hp, max_hp, ahead, notes),
                  kind=f"upgrade, floor {floor}")
    if isinstance(ans, dict):
        m = difflib.get_close_matches(str(ans.get("card", "")).strip(), cards, n=1, cutoff=0.75)
        if m:
            return m[0], str(ans.get("reason", ""))[:200]
    return None, "the LLM gave no usable answer"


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


def shop_prompt(shop: sh.Shop, run: sh.ShopRun, rules: sh.ShopPlan, relic: str | None = None,
                notes: list[str] = ()) -> str:
    deck = run.deck
    guide = guide_for(run.build, run.committed_at, deck)
    shops = cx.map_guide_section("5.")  # the user's pathing guide on shops and gold
    if shops:
        guide += "\n\n" + shops
    learned = rules_for(run.build, run.committed_at, "shop")
    if learned:
        guide += "\n\nRules learned from past runs (follow them):\n" + "\n".join(f"- {r}" for r in learned)
    room = run.potion_room
    lines = [guide, "", f"Floor {run.floor}. HP {run.hp}/{run.max_hp} ({hp_note(run.hp, run.max_hp)}). GOLD {run.gold}.",
             f"Current build: {run.build}" + (f" (committed on floor {run.committed_at})" if run.committed_at else ""),
             "Deck: " + ", ".join(sorted(d.name for d in deck.cards)), "Deck summary: " + deck_stats(deck),
             f"Potions: {run.potions_held} held, {run.potion_slots} slots: "
             + (f"you may buy at most {room}." if room else "buy none.")]
    if run.last:
        lines.append("This is the LAST shop before the final boss: gold kept is worth nothing. Go on buying with what is left "
                     "as long as something helps in the remaining fights, such as cheap Block for the boss.")
    if run.relics:
        lines.append("Relics owned: " + "; ".join(cx.relic_line(r) or r for r in run.relics))
    at = len(lines)
    lines += ["", "For sale:"]
    for b in sh.wares(shop, run):
        if b.kind == "card":
            o = shop.cards[b.index]
            known = offer_line(o)
        elif b.kind == "relic":
            known = "Relic " + (cx.relic_line(b.name) or f"{b.name}: {shop.relics[b.index].text}")
        elif b.kind == "potion":
            known = f"Potion {b.name}: {shop.potions[b.index].text}"
        else:
            known = f"{sh.REMOVAL}: removes {b.target} from the deck"
        lines.append(f"- {known} PRICE {b.price}" + ("" if b.price <= run.gold else " (too expensive)"))
    if any(cx.is_new(o.name, o.text) for o in shop.cards):
        lines.append(NEW_CARD_HINT)
    if relic:
        lines.append(f"\nOf the relics you can afford, {relic} fits this deck best.")
    lines.append("\nThe built-in rules would buy: " + (", ".join(b.name for b in rules.buys) or "nothing") + ".")
    return "\n".join(with_notes(lines, at, notes))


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
        said = str(a).strip().lower()
        on_sale = [b.name.lower() for b in left]
        # The list says "Relic Anchor: ..." and the LLM copies that. (A potion can be called "Potion of ...".)
        m = [n for said in (said, re.sub(r"^(?:relic|potion|card)\s+", "", said))
             for n in difflib.get_close_matches(said, on_sale, n=1, cutoff=0.75)]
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


def decide_shop(shop: sh.Shop, run: sh.ShopRun, notes: list[str] = ()) -> ShopChoice:
    """What to buy, best first. The LLM decides; the rules (shop.plan) are the fallback. With two or more
    affordable relics decide_relic says which one fits; its build answer is not used here (a relic that is
    only looked at must not decide the build)."""
    relic = None
    can_pay = [(r.name, r.text) for r in shop.relics if r.price <= run.gold and r.name not in run.relics]
    if len(can_pay) > 1:
        rc = decide_relic(can_pay, run.deck, run.floor, run.build, run.committed_at, run.hp, run.max_hp, run.relics,
                          place="shop", notes=notes)
        relic = can_pay[rc.pick][0] if rc.source == "llm" else None
        if llm.last["error"].startswith("no answer"):  # Ollama is down or stuck: do not wait for it twice
            rules = sh.plan(shop, run)
            return ShopChoice(rules.buys, f"rules (the LLM did not answer): {rules.why}", "rules")
    rules = sh.plan(shop, run, relic)
    if not any(b.price <= run.gold and (b.kind != "potion" or run.potion_room) for b in sh.wares(shop, run)):
        return ShopChoice([], "nothing here can be bought", "rules")
    user = shop_prompt(shop, run, rules, relic, notes)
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


def moved_target(step: tuple, foes: list[tuple[float, int]], c: Combat) -> tuple | None:
    """The planned play with its target's number as it is now. foes: (x, max HP) of the enemies the plan was made with.
    The numbers shift when an enemy falls or is not read (run 15 hit two others). None: the target is not there."""
    name, t = step
    if t is None or not 0 <= t < len(foes):
        return step
    x, most = foes[t]
    near = [j for j, e in enumerate(c.enemies) if e.max_hp == most and abs(e.x - x) < 0.04]
    if not near:
        return None
    return PotionStep(name, near[0]) if isinstance(step, PotionStep) else (name, near[0])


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
