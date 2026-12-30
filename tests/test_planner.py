"""Planner checks on made-up combat states (run: python -m tests.test_planner)."""

import sys

from stsbot.giant import NAME, Eruption, prompt_line
from stsbot.cards import effects_for, parse
from stsbot.planner import plan_turn
from stsbot.screen import Card, Combat, Enemy

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


def hand(*cards):
    out = []
    for i, (name, cost, text, kind) in enumerate(cards):
        c = Card(name, cost, 0.3 + i * 0.08, 0.82)
        c.effects = effects_for(name, text, kind)
        out.append(c)
    return out


S = ("Strike", 1, "Deal 6 damage.", "Attack")
D = ("Defend", 1, "Gain 5 Block.", "Skill")
B = ("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")

# Card text parsing.
e = parse("Deal 5 damage 3 times.", "Attack")
check("multi-hit", (e.damage, e.hits, e.needs_target), (5, 3, True))
e = parse("Deal 8 damage to ALL enemies.", "Attack")
check("all enemies", (e.damage, e.all_enemies, e.needs_target), (8, True, False))
e = parse("Gain 8 Biock. Draw 1 card.", "Skill")
check("block + draw with OCR slip", (e.block, e.draw), (8, 1))
check("unreadable starter falls back", effects_for("Strike+", "", "Attack").damage, 6)
check("curse is unplayable", parse("Unplayable.", "Curse").unplayable, True)

# A lethal hit beats blocking.
c = Combat(50, 80, 0, 1, 3, 3, hand(S, D), [Enemy(5, 40, 0.75, 0.7, 20, 1)])
p = plan_turn(c)
check("kill instead of block", [(a.card, a.target) for a in p.actions], [(0, 0)])

# Enemy attacking hard and out of reach: block first, then attack with what is left.
c = Combat(50, 80, 0, 2, 3, 3, hand(S, D), [Enemy(40, 40, 0.75, 0.7, 12, 1)])
p = plan_turn(c)
check("block a big hit", sorted(c.hand[a.card].name for a in p.actions), ["Defend", "Strike"])

# Bash before Strikes so they hit the Vulnerable enemy.
c = Combat(50, 80, 0, 3, 3, 1, hand(S, B), [Enemy(40, 40, 0.75, 0.7, 0, 1)])
p = plan_turn(c)
check("bash first", [c.hand[a.card].name for a in p.actions], ["Bash", "Strike"])

# Two enemies: finish the one that can die.
c = Combat(50, 80, 0, 1, 3, 2, hand(S), [Enemy(30, 30, 0.65, 0.7, 6, 1), Enemy(6, 20, 0.8, 0.7, 6, 1)])
p = plan_turn(c)
check("finish the weaker one", [(a.card, a.target) for a in p.actions], [(0, 1)])

# No energy: end turn.
c = Combat(50, 80, 0, 0, 3, 2, hand(S, D), [Enemy(30, 30, 0.75, 0.7, 6, 1)])
check("no energy ends turn", plan_turn(c).actions, [])

# Enemy block soaks damage: with 6 block on the 8 HP enemy, Strike cannot kill it, so hit the other.
c = Combat(50, 80, 0, 1, 3, 2, hand(S), [Enemy(30, 30, 0.65, 0.7, 6, 1), Enemy(6, 20, 0.8, 0.7, 6, 1, block=6)])
check("block soaks damage", [(a.card, a.target) for a in plan_turn(c).actions], [(0, 0)])

# Vulnerable already on the enemy (read from its status icon): Strike deals 9 and kills a 9 HP enemy.
c = Combat(50, 80, 0, 1, 3, 2, hand(S, D), [Enemy(9, 30, 0.75, 0.7, 20, 1, statuses={"Vulnerable": 1})])
check("existing Vulnerable counted", [(a.card, a.target) for a in plan_turn(c).actions], [(0, 0)])

# A non-attack intent brings no damage: no reason to block, so attack.
c = Combat(50, 80, 0, 1, 3, 2, hand(S, D), [Enemy(30, 30, 0.75, 0.7, 1, 1, intent_attack=False)])
check("non-attack intent", [c.hand[a.card].name for a in plan_turn(c).actions], ["Strike"])

# User rule: block first at any HP; kill only when that saves at least as much HP.
c = Combat(80, 80, 0, 1, 3, 2, hand(S, D), [Enemy(30, 30, 0.75, 0.7, 8, 1)])
check("full HP, 8 coming: Defend over Strike", [c.hand[a.card].name for a in plan_turn(c).actions], ["Defend"])

c = Combat(60, 80, 0, 2, 3, 2, hand(S, S, D), [Enemy(30, 30, 0.75, 0.7, 4, 1)])
check("small hit: block it, then attack with the rest",
      sorted(c.hand[a.card].name for a in plan_turn(c).actions), ["Defend", "Strike"])

# Killing a non-attacker while another enemy hits for 6: block instead.
c = Combat(60, 80, 0, 1, 3, 2, hand(S, D), [Enemy(5, 20, 0.65, 0.7, 0, 1, intent_attack=False),
                                           Enemy(30, 30, 0.8, 0.7, 6, 1)])
check("no kill that costs HP elsewhere", [c.hand[a.card].name for a in plan_turn(c).actions], ["Defend"])

# Killing the attacker saves 9 HP, blocking saves 5: kill.
c = Combat(60, 80, 0, 1, 3, 2, hand(S, D), [Enemy(6, 20, 0.75, 0.7, 9, 1)])
check("kill when it saves more HP than blocking", [(c.hand[a.card].name, a.target) for a in plan_turn(c).actions],
      [("Strike", 0)])

# Nothing coming: attack with everything.
c = Combat(60, 80, 0, 2, 3, 2, hand(S, D, S), [Enemy(30, 30, 0.75, 0.7, 0, 1, intent_attack=False)])
check("no attack coming: all damage", sorted(c.hand[a.card].name for a in plan_turn(c).actions), ["Strike", "Strike"])

# Infection in hand: 3 damage at the end of the turn counts as coming damage, so it blocks for it.
inf = Card("Infection", None, 0.6, 0.82)
inf.effects = effects_for("Infection", "Unplayable. At the end of your turn, if this is in your Hand, take 3 damage.",
                          "Status")
c = Combat(20, 80, 0, 1, 3, 2, hand(S, D) + [inf], [Enemy(30, 30, 0.75, 0.7, 0, 1, intent_attack=False)])
check("end-of-turn status damage is blocked", [c.hand[a.card].name for a in plan_turn(c).actions], ["Defend"])

# Two ways to stop 5 damage: Defend (5 for 1) or a 2-energy 8-block card. Take the efficient one.
WALL = ("Clunky Wall", 2, "Gain 8 Block.", "Skill")
c = Combat(60, 80, 0, 2, 3, 2, hand(WALL, D), [Enemy(30, 30, 0.75, 0.7, 5, 1)])
check("cheapest block that stops the hit", [c.hand[a.card].name for a in plan_turn(c).actions], ["Defend"])

# A card that exhausts from the hand is worth playing when a curse or status card is in hand.
TG = ("True Grit", 1, "Gain 7 Block. Exhaust a random card in your Hand.", "Skill")
inj = Card("Injury", None, 0.7, 0.82)
inj.effects = effects_for("Injury", "Unplayable.", "Curse")
c = Combat(60, 80, 0, 1, 3, 2, hand(TG, S) + [inj], [Enemy(30, 30, 0.75, 0.7, 0, 1, intent_attack=False)])
check("exhaust the curse rather than Strike", [c.hand[a.card].name for a in plan_turn(c).actions], ["True Grit"])

# True Grit exhausts at random: what the plan still needs is played before it (2026-12-29)
opts = []
c = Combat(30, 80, 0, 2, 3, 12, hand(TG, D, S), [Enemy(81, 222, 0.75, 0.7, 14, 1)])
check("Defend before True Grit", [c.hand[a.card].name for a in plan_turn(c, opts).actions], ["Defend", "True Grit"])
check("in the options too, each first play once", ([[c.hand[a.card].name for a in p.actions] for p in opts if len(p.actions) == 2
      and {c.hand[a.card].name for a in p.actions} == {"Defend", "True Grit"}], len(opts)), ([["Defend", "True Grit"]], len(
      {(c.hand[p.actions[0].card].name, p.actions[0].target) if p.actions else None for p in opts})))
RIT = ("Forgotten Ritual", 1, "If you Exhausted a card this turn, gain 3 Energy.", "Skill")
c = Combat(30, 80, 0, 2, 3, 12, hand(TG, RIT, S, S, S), [Enemy(81, 222, 0.75, 0.7, 14, 1)])
names = [c.hand[a.card].name for a in plan_turn(c).actions]
check("but True Grit stays before what needs an exhausted card", names[:2], ["True Grit", "Forgotten Ritual"])

# Slippery: each hit deals 1 while stacks remain.
from stsbot.planner import describe
slip = Enemy(30, 30, 0.7, 0.7, 0, 1)
slip.statuses["Slippery"] = 2
c = Combat(60, 80, 0, 3, 3, 1, hand(S, S, S), [slip])
best = plan_turn(c)
check("three Strikes into Slippery 2: 1 + 1 + 6", "deal 8" in best.why, True)
W = ("Whirlwind", None, "Deal 5 damage to ALL enemies X times.", "Attack")
ww = hand(W, S)
ww[0].x_cost = True
c = Combat(60, 80, 0, 3, 3, 1, ww, [Enemy(30, 30, 0.7, 0.7, 0, 1)])
opts = []
best = plan_turn(c, opts)
check("X-cost: Strike then Whirlwind with the 2 energy left (6 + 2 x 5)", "deal 16" in best.why, True)
alone = next(p for p in opts if p.actions and c.hand[p.actions[0].card].name == "Whirlwind")
check("X-cost Whirlwind alone spends all 3 energy: 3 hits of 5", "deal 15" in alone.why, True)
slip2 = Enemy(30, 30, 0.7, 0.7, 0, 1)
slip2.statuses["Slippery"] = 3
ww2 = hand(W, B)
ww2[0].x_cost = True
c = Combat(60, 80, 0, 2, 3, 1, ww2, [slip2])
opts = []
plan_turn(c, opts)
whirl = next(p for p in opts if p.actions and c.hand[p.actions[0].card].name == "Whirlwind")
bash = next(p for p in opts if p.actions and c.hand[p.actions[0].card].name == "Bash")
check("Slippery: Whirlwind's 2 hits use stacks, Bash alone deals 1", ("deal 2" in whirl.why, "deal 1" in bash.why), (True, True))

# Soul Fysh, run 5 of 2026-12-22: Stomp gets cheaper with each Attack, and Intangible lets a hit deal only 1.
STOMP = ("Stomp", 3, "Deal 12 damage to ALL enemies. Costs 1 less for each Attack played this turn.", "Attack")
c = Combat(60, 80, 0, 3, 3, 4, hand(STOMP, S), [Enemy(18, 211, 0.7, 0.7, 30, 1)])
best = plan_turn(c)
check("Strike first makes Stomp cost 2: a kill", ([c.hand[a.card].name for a in best.actions], "kill 1" in best.why),
      (["Strike", "Stomp"], True))
fysh = Enemy(60, 211, 0.7, 0.7, 0, 1)
fysh.statuses["Intangible"] = 1
check("a hit on Intangible deals 1", "deal 1," in plan_turn(Combat(60, 80, 0, 2, 3, 5, hand(B), [fysh])).why, True)

# Cards that hurt at the end of the turn.
from stsbot.cards import parse as _parse
bk = _parse("At the end of your turn, if this is in your Hand, lose 6 HP.", "Status")
check("Beckon: lost HP at the end of the turn", (bk.end_loss, bk.end_hurt), (6, 0))
check("Burn: damage at the end of the turn", _parse("At the end of your turn, if this is in your Hand, take 2 damage.", "Status").end_hurt, 2)
check("Regret: per card in hand", _parse("At the end of your turn, if this is in your Hand, lose 1 HP for each card in your Hand.", "Curse").loss_per_card, 1)
check("a play condition is read", _parse("Can only be played if you have 3 or more cards in your Exhaust Pile. Deal 17 damage to ALL enemies.", "Attack").condition,
      "you have 3 or more cards in your Exhaust Pile")
BK = ("Beckon", 1, "At the end of your turn, if this is in your Hand, lose 6 HP.", "Status")
c = Combat(40, 80, 0, 1, 3, 1, hand(BK, D), [Enemy(30, 30, 0.7, 0.7, 0, 1)])
best = plan_turn(c)
check("with nothing attacking, Beckon is played to avoid losing 6 HP", describe(c, best).startswith("Beckon"), True)
c = Combat(40, 80, 0, 1, 3, 1, hand(BK, D), [Enemy(30, 30, 0.7, 0.7, 5, 1)])
best = plan_turn(c)
check("Beckon's 6 lost HP beat blocking 5", describe(c, best).startswith("Beckon"), True)
CL = ("Clash", 0, "Can only be played if every card in your Hand is an Attack. Deal 14 damage.", "Attack")
c = Combat(40, 80, 0, 3, 3, 1, hand(CL, D), [Enemy(30, 30, 0.7, 0.7, 0, 1)])
o = []
plan_turn(c, o)
check("Clash is not played while a Skill is in hand", any(p.actions and c.hand[p.actions[0].card].name == "Clash" for p in o), False)
# Powers count more early in a fight.
PW = ("Inflame", 1, "Gain 2 Strength.", "Power")
early = plan_turn(Combat(40, 80, 0, 1, 3, 1, hand(PW), [Enemy(90, 90, 0.7, 0.7, 0, 1)])).score
late = plan_turn(Combat(40, 80, 0, 1, 3, 7, hand(PW), [Enemy(90, 90, 0.7, 0.7, 0, 1)])).score
check("a Power is worth more on turn 1 than on turn 7", early > late, True)

# Infection read with its words out of order: the card list fills in the end-of-turn damage.
from stsbot.cards import fill_from_known
inf = effects_for("Infection", "Unplayable. end your the of At turn, if this is Hand, take 3 inyour damage.", "Status")
check("scrambled text alone misses Infection's damage", inf.end_hurt, 0)
fill_from_known(inf, "At the end of your turn, if this is in your Hand, take 3 damage.", "Status")
check("the card list fills it in", inf.end_hurt, 3)
cards = hand(D, ("Infection", None, "At the end of your turn, if this is in your Hand, take 3 damage.", "Status"))
c = Combat(35, 80, 0, 1, 3, 7, cards, [Enemy(12, 20, 0.7, 0.7, 0, 1)])
best = plan_turn(c)
check("nothing attacking, 1 energy, Infection in hand: Defend blocks its 3 damage", describe(c, best).startswith("Defend"), True)

hard = Enemy(20, 24, 0.75, 0.7, 0, 1, intent_attack=False)
hard.statuses["Hard to Kill"] = 9
c = Combat(60, 80, 0, 1, 3, 2, hand(("Ultimate Strike", 1, "Deal 14 damage.", "Attack")), [hard])
check("Hard to Kill 9: a 14 damage hit takes 9", "deal 9" in plan_turn(c).why, True)
c = Combat(60, 80, 0, 1, 3, 2, hand(("Ultimate Strike", 1, "Deal 14 damage.", "Attack"),
                                    ("Twin Strike", 1, "Deal 6 damage 2 times.", "Attack")), [hard])
check("two small hits beat one big one there", [c.hand[a.card].name for a in plan_turn(c).actions], ["Twin Strike"])

shelled = Enemy(75, 75, 0.75, 0.7, 10, 1, intent_attack=True)
shelled.statuses["Hardened Shell"] = 6
c = Combat(60, 80, 0, 2, 3, 2, hand(S, S, D), [shelled])
check("Hardened Shell 6 left: one Strike, then block", sorted(c.hand[a.card].name for a in plan_turn(c).actions), ["Defend", "Strike"])

B = ("Bloodletting", 0, "Lose 3 HP. Gain .", "Skill")
b = hand(B)[0].effects
check("Bloodletting: its energy is known though the icons are not read", (b.self_loss, b.energy, b.known), (3, 2, True))
c = Combat(50, 80, 0, 1, 3, 2, hand(B, S), [Enemy(60, 60, 0.75, 0.7, 0, 1, intent_attack=False)])
check("no HP paid for nothing", [c.hand[a.card].name for a in plan_turn(c).actions], ["Strike"])
c = Combat(50, 80, 0, 0, 3, 2, hand(B, D, D), [Enemy(60, 60, 0.75, 0.7, 20, 1, intent_attack=True)])
check("3 HP paid to block 10", sorted(c.hand[a.card].name for a in plan_turn(c).actions), ["Bloodletting", "Defend", "Defend"])
c.hp = 3
check("never when it would kill", plan_turn(c).actions, [])

# The Waterfall Giant explodes one turn after it is at 0 HP (run 2 of 2026-12-22 ended both turns without block).
BOSS = Enemy(12, 240, 0.75, 0.7, 13, 1, intent_attack=True, statuses={"Steam Eruption": 36})
er = Eruption()
check("no other fight gets a stand-in", er.stand_in(Combat(37, 80, 0, 3, 3, 10, [], [])), None)
er.see(BOSS, 10)
check("Steam Eruption: the higher of the number read and 15 + 3 a turn", er.steam, 39)
check("20 at the start from Ascension 9", Eruption.expected(10, 9), 44)
check("while it lives nothing changes", er.stand_in(Combat(37, 80, 0, 3, 3, 10, [], [BOSS])), None)
dying = Combat(37, 80, 0, 1, 3, 10, hand(S, D), [])
dying.enemies = [er.stand_in(dying)]
check("the turn it falls: nothing comes", (dying.enemies[0].incoming, plan_turn(dying).actions), (0, []))
last = Combat(37, 80, 0, 3, 3, 11, hand(S, D, S, D), [])
last.enemies = [er.stand_in(last)]
check("the next turn: the explosion", last.enemies[0].incoming, 39)
check("all block, no attacks", [last.hand[a.card].name for a in plan_turn(last).actions], ["Defend", "Defend"])
check("it is told as such", ("EXPLODES FOR 39" in prompt_line(last.enemies[0], NAME), "at 0 HP" in prompt_line(BOSS, NAME),
                             prompt_line(BOSS, "Vantom")), (True, True, ""))

# Lagavulin Matriarch, run 3 of 2026-12-22: "Dexterity 4" on screen was -4.
from types import SimpleNamespace  # noqa: E402

from stsbot import bot, brain, context as cx  # noqa: E402
from stsbot.cards import is_minus  # noqa: E402
from stsbot.ocr import Line  # noqa: E402
from stsbot.screen import screen_kind  # noqa: E402

check("Dexterity -4: Defend shows 1", is_minus(4, [(1, 5), (4, 8)]), True)
check("Dexterity +4: Defend shows 9", is_minus(4, [(9, 5)]), False)
check("with Frail: 5 + 4 gives 6", is_minus(4, [(6, 5)], 0.75), False)
check("a card whose number was not read says nothing", is_minus(4, [(5, 5)]), None)
# Body Slam, Entrench and Barricade: the bot knew the build, but its simulator left these cards out
SLAM = "Deal damage equal to your Block."


def block_deck(block, *cards, energy=3, damage=0, **statuses):
    kinds = {"Body Slam": ("Attack", SLAM, 1), "Entrench": ("Skill", "Double your Block.", 2), "Defend": ("Skill", "Gain 5 Block.", 1),
             "Barricade": ("Power", "Block is not removed at the start of your turn.", 3), "Strike": ("Attack", "Deal 6 damage.", 1)}
    hand = [Card(n, kinds[n][2], 0.4, 0.82, effects_for(n, kinds[n][1], kinds[n][0])) for n in cards]
    return Combat(60, 80, block, energy, 3, 2, hand, [Enemy(150, 150, 0.7, 0.7, damage, 1)], statuses=statuses)


def order(c):
    return [c.hand[a.card].name for a in plan_turn(c).actions]


check("Body Slam hits for the block", plan_turn(block_deck(20, "Body Slam")).why, "deal 20, kill 0, take 0 of 0")
check("with Strength 3 and Weak", plan_turn(block_deck(21, "Body Slam", Strength=3, Weak=1)).why, "deal 18, kill 0, take 0 of 0")
check("block first, then Body Slam", order(block_deck(0, "Body Slam", "Defend", "Defend"))[-1], "Body Slam")
check("Entrench before Body Slam", (order(block_deck(20, "Body Slam", "Entrench")), plan_turn(block_deck(20, "Body Slam", "Entrench")).block_after),
      (["Entrench", "Body Slam"], 40))
check("with Barricade block is worth having when nothing attacks", order(block_deck(0, "Defend", Barricade=1)), ["Defend"])
check("without it, it is not", order(block_deck(0, "Defend")), [])

from stsbot.cards import doubled_digit  # noqa: E402

check("Strength 13 when the attacks show +3", doubled_digit(13, [(9, 6), (11, 8)]), 3)
check("a real Strength 13 stays", (doubled_digit(13, [(19, 6)]), doubled_digit(13, []), doubled_digit(3, [(9, 6)])), (13, 13, 3))
cx.available = lambda: True
cx.card = lambda n: {"Defend": {"type": "Skill", "text": "Gain 5 Block."}, "Strike": {"type": "Attack", "text": "Deal 6 damage."}}.get(n)
b = SimpleNamespace(minus={})
c = Combat(29, 80, 0, 3, 3, 10, hand(("Defend", 1, "Gain 1 Block.", "Skill"), ("Strike", 1, "Deal 4 damage.", "Attack")), [],
           statuses={"Dexterity": 4, "Strength": 2})
bot.Bot.fix_signs(b, c)
check("both get their minus", c.statuses, {"Dexterity": -4, "Strength": -2})
c2 = Combat(29, 80, 0, 0, 3, 10, [], [], statuses={"Dexterity": 4})
bot.Bot.fix_signs(b, c2)
check("and keep it with no card in hand to tell", c2.statuses, {"Dexterity": -4})
check("Qwen4 is told what the card gives now", "gives 1 block," in brain.shown_now(c.hand[0]), True)
check("nothing is added when the card is unchanged", brain.shown_now(hand(D)[0]), "")


def screen_of(*texts):
    return screen_kind([Line(t, (900, 200 + 90 * i if i + 1 < len(texts) else 900, 200, 40), 1.0) for i, t in enumerate(texts)], 1920, 1080)


check("both end screens of a lost run", (screen_of("Defeated!", "Death is whimsical today.", "Continue"),
      screen_of("Defeated!", "The Ironclad was cut in half by the Lagavulin Matriarch.", "Main Menu")), ("game_over", "game_over"))
check("a title never seen before: the button tells", (screen_of("Desecrated", "Continue"), screen_of("Desecrated", "Main Menu"),
      screen_of(*["more"] * 9, "Continue")), ("game_over", "game_over", "unknown"))
check("the last end screen, with the run's points", screen_of("Desecrated", *["Floors climbed 17"] * 12, "Main Menu"), "game_over")
check("a story about someone defeated is none", screen_of("It was defeated long ago.", "Leave"), "unknown")

TOP = Line("88/98", (150, 20, 80, 20), 1.0)
BUGS = [Line(t, (1100, 300 + 90 * i, 500, 40), 1.0) for i, t in enumerate(("Bugslayer", "The insects, sensing defeat, scatter.", "Leave"))]
check("an event that tells of defeat, with HP left (run 6)", (screen_kind([TOP] + BUGS, 1920, 1080), screen_kind(BUGS, 1920, 1080)),
      ("unknown", "game_over"))
check("a short title counts with HP left", screen_kind([TOP, Line("Victory!", (900, 300, 200, 40), 1.0)], 1920, 1080), "game_over")

DEAD = [Line("0/80", (150, 20, 80, 20), 1.0)] + [Line(t, (900, 250 + 50 * i, 120, 30), 1.0) for i, t in enumerate(
    ("Devastation", "Death is whimsical today.", "99", "2", "10", "5", "Anchor", "1"))] + [Line("Continue", (900, 900, 120, 40), 1.0)]
check("a thief got away: the rewards are there all the same", (screen_of("Mugged...", "Dexterity Potion", "Skip"),
      screen_of("You were mugged once.", "Leave")), ("loot", "unknown"))
check("a new title with many lines, and no HP left", (screen_kind(DEAD, 1920, 1080), screen_kind([TOP] + DEAD[1:], 1920, 1080)),
      ("game_over", "unknown"))

def asks_for(text, fy):
    return screen_kind([TOP, Line("Symbiote", (300, 200, 200, 40), 1.0), Line(text, (1100, int(fy * 1080), 400, 30), 1.0)], 1920, 1080)


check("an event's option speaks of choosing a card (Symbiote, run 7)", [asks_for(f"Choose a card to {w}.", 0.7)
      for w in ("Transform", "Upgrade", "Remove")], ["unknown"] * 3)
check("the card lists say it at the bottom", [asks_for(f"Choose a card to {w}.", 0.96) for w in ("Upgrade", "Remove")],
      ["upgrade_select", "remove_select"])
check("the card reward", asks_for("Choose a Card", 0.2), "card_choice")

# The boss's zoomed-out fight, run 4: Strength 3 under the bar was read as 3 block.
from stsbot.screen import read_combat  # noqa: E402


def fight_of(bar_y, *numbers):
    seen = [("37/80", 0.08, 0.03), ("3/3", 0.08, 0.82), ("37/80", 0.25, bar_y), ("120/240", 0.75, bar_y), ("Turn 9", 0.9, 0.8)]
    c = read_combat([Line(t, (int(x * 1920) - 10, int(y * 1080) - 10, 20, 20), 1.0) for t, x, y in seen + list(numbers)], 1920, 1080)
    return c.block, [n for _, _, n in c.status_slots]


check("a number under the bar is a status, also zoomed out", fight_of(0.68, ("3", 0.21, 0.717)), (0, [3]))
check("850 is no status (run 21: Strength 850)", fight_of(0.68, ("850", 0.21, 0.717)), (0, []))
check("one beside the bar is block, both are read", fight_of(0.68, ("8", 0.19, 0.679), ("3", 0.21, 0.717)), (8, [3]))
check("the block number read twice is no status (run 11)", fight_of(0.733, ("5", 0.196, 0.733), ("5", 0.215, 0.733), ("2", 0.207, 0.758)), (5, [2]))
FOG = [("70/80", 0.08, 0.03), ("3/3", 0.08, 0.82), ("70/80", 0.25, 0.679), ("61/80", 0.744, 0.67), ("Turn 3", 0.9, 0.8),
       ("7/7", 0.56, 0.541), ("8", 0.546, 0.367), ("1/2", 0.56, 0.45), ("40/50", 0.56, 0.52)]
fog = read_combat([Line(t, (int(x * 1920) - 10, int(y * 1080) - 10, 20, 20), 1.0) for t, x, y in FOG], 1920, 1080)
check("Living Fog's bomb hangs higher than the others (run 23)", sorted((e.hp, e.max_hp, e.intent_damage) for e in fog.enemies),
      [(7, 7, 8), (61, 80, 0)])
check("the usual size", fight_of(0.698, ("5", 0.187, 0.697), ("2", 0.207, 0.738)), (5, [2]))



def between(own="37/80"):
    """The player stands between two enemies (Crusher and Rocket, run 16)."""
    c = read_combat([Line(t, (int(x * 1920) - 10, int(y * 1080) - 10, 20, 20), 1.0) for t, x, y in (
        ("37/80", 0.08, 0.03), ("3/3", 0.08, 0.82), ("150/209", 0.2, 0.7), (own, 0.45, 0.7), ("180/199", 0.75, 0.7),
        ("Turn 2", 0.9, 0.8))], 1920, 1080)
    return round(c.player_x, 2), [e.hp for e in c.enemies]


check("run 16: the left bar is an enemy's, the player's is the one with their HP", (between(), between("87/80")),
      ((0.45, [150, 180]), (0.45, [150, 180])))

# Cards whose effect depends on the hand or on what was played before (run 7: Second Wind).
SW = ("Second Wind", 1, "Exhaust all non-Attack cards in your Hand. Gain 5 Block for each card Exhausted.", "Skill")


def played(cards, energy, damage=30, foe=99, **more):
    c = Combat(50, 80, 0, energy, 3, 3, hand(*cards), [Enemy(foe, 99, 0.75, 0.7, damage, 1)], **more)
    p = plan_turn(c)
    return [c.hand[a.card].name for a in p.actions], p


check("Second Wind with two block cards", played([SW, D, D], 1)[1].block_after, 10)
check("only Attacks in hand: it gives nothing", played([SW, S], 1)[0], ["Strike"])
check("what it exhausts cannot be played any more", len(played([SW, D], 3, 0)[0]) < 2 or played([SW, D], 3)[0] == ["Defend"], True)
FF = ("Fiend Fire", 2, "Exhaust your Hand. Deal 7 damage for each card Exhausted.", "Attack")
check("Fiend Fire hits once for each card", "deal 21" in played([FF, S, S, D], 2, 0)[1].why, True)
RITUAL = ("Forgotten Ritual", 1, "If you Exhausted a card this turn, gain 3 Energy.", "Skill")
from stsbot.cards import fill_from_known
e = fill_from_known(effects_for("Forgotten Ritual", "Gain Exhaust.", "Skill"), RITUAL[2], "Skill")
check("a text read without its words: the card file's counts", (e.known, e.spent_energy), (True, 3))
e = fill_from_known(effects_for("Strike", "Deal 9 damage.", "Attack"), "Deal 6 damage.", "Attack")
check("what was read stays", e.damage, 9)
check("no energy without an exhausted card", played([RITUAL, S, S], 1, 0)[0], ["Strike"])
check("energy after one", len(played([RITUAL, S, S], 1, 0, exhausted=True)[0]), 3)
EYE = ("Evil Eye", 1, "Gain 8 Block. Gain another 8 Block if you have Exhausted a card this turn.", "Skill")
check("Evil Eye", [played([EYE], 1, exhausted=x)[1].block_after for x in (False, True)], [8, 16])
RAGE = ("Rage", 0, "Whenever you play an Attack this turn, gain 3 Block.", "Skill")
check("Rage gives block for the Attacks after it", (played([S, RAGE, S], 2)[0][0], played([S, RAGE, S], 2)[1].block_after), ("Rage", 6))
check("Rage alone gives none", played([RAGE], 0)[1].block_after, 0)
EXPECT = ("Expect a Fight", 2, "Gain 1 Energy for each Attack in your Hand.", "Skill")
check("Expect a Fight", "deal 18" in played([EXPECT, S, S, S], 2, 0)[1].why, True)
# the same names in version 0.111.1
EXPECT = ("Expect a Fight", 3, "Gain 15 Block. Gains 5 additional Block for each Strength you have.", "Skill")
FLEX = ("Flex", 0, "Gain 2 Strength.", "Skill")
check("Expect a Fight: 5 more block for each Strength gained before it",
      [played([EXPECT, *more], 3)[1].block_after for more in ((), (FLEX,))], [15, 25])
SPITE = ("Spite", 0, "Deal 5 damage. If you lost HP this turn, hits 2 times.", "Attack")
check("Spite hits twice once HP was lost", ["deal 10" in played([SPITE], 0, 0, hurt=x)[1].why for x in (False, True)], [False, True])
HEMO = ("Hemokinesis", 1, "Lose 2 HP. Deal 15 damage.", "Attack")
check("so it comes after the card that costs HP", played([SPITE, HEMO], 1, 9, foe=25)[0], ["Hemokinesis", "Spite"])
PACT = ("Pact's End", 0, "If you have 3 or more cards in your Exhaust Pile, deal 18 damage to ALL enemies.", "Attack")
check("Pact's End waits for three exhausted cards", [played([PACT], 0, 0, ashes=n)[0] for n in (2, 3)], [[], ["Pact's End"]])
DRUM = ("Drum of Battle", 1, "Draw 2 cards. When this card is Exhausted, gain 2 Energy.", "Skill")
check("Drum of Battle gives no energy when played", len(played([DRUM, S, S], 1, 0)[0]), 1)
check("but when Second Wind exhausts it", played([DRUM, SW, S, S], 1, 0)[0], ["Second Wind", "Strike", "Strike"])
check("Conflagration hits four times", parse("Deal 2 damage to ALL enemies 4 times.", "Attack").hits, 4)
check("Stoke gives a card for each one exhausted",
      parse("Exhaust your Hand. Add 1 random Upgraded card into your Hand for each card Exhausted.", "Skill").draw, 1)
SHOCK = parse("Apply 3 Weak and Vulnerable to ALL enemies.", "Skill")
check("Shockwave", (SHOCK.weak, SHOCK.vulnerable, SHOCK.all_enemies), (3, 3, True))
TREMBLE = ("Tremble", 1, "Apply 3 Vulnerable.", "Skill")
COL = ("Colossus", 1, "Gain 4 Block. You receive 50% less damage from Vulnerable enemies this turn.", "Skill")
check("Colossus halves the attack of a Vulnerable enemy", "take 11 of 15" in played([COL, TREMBLE], 2)[1].why, True)
check("not of another one", "take 26 of 30" in played([COL], 1)[1].why, True)
BARRIER = ("Flame Barrier", 2, "Gain 12 Block. Whenever you are attacked this turn, deal 4 damage back.", "Skill")
check("Flame Barrier hits back", (parse(BARRIER[2], "Skill").reflect, parse(BARRIER[2], "Skill").damage), (4, 0))
FREE = ("Unrelenting", 2, "Deal 14 damage. The next Attack you play costs 0 Energy.", "Attack")
HEAVY = ("Bludgeon", 3, "Deal 32 damage.", "Attack")
check("Unrelenting makes the next Attack free", played([HEAVY, FREE, S], 2, 0)[0], ["Unrelenting", "Bludgeon"])
TWICE = ("One-Two Punch", 1, "This turn, your next Attack is played an extra time.", "Skill")
check("One-Two Punch: the biggest Attack after it", ("deal 70" in played([S, TWICE, HEAVY], 5, 0)[1].why, played([S, TWICE, HEAVY], 4, 0)[0]),
      (True, ["One-Two Punch", "Bludgeon"]))
BOMB = ("The Bomb", 2, "At the end of 3 turns, deal 40 damage to ALL enemies.", "Skill")
check("The Bomb does nothing now", (parse(BOMB[2], "Skill").damage, parse(BOMB[2], "Skill").bomb), (0, 40))
check("but is worth it in a long fight", played([BOMB, S], 2, 0)[0], ["The Bomb"])
check("not in a short one", played([BOMB, S], 2, 0, foe=20)[0], ["Strike"])
NOT_YET = ("Not Yet", 2, "Heal 10 HP. Exhaust.", "Skill")
check("Not Yet when nothing attacks", played([NOT_YET, S], 2, 0)[0], ["Not Yet"])
check("block for a big attack comes first", played([NOT_YET, D, D, D], 3, 30)[0], ["Defend"] * 3)
check("Infernal Blade is played", played([("Infernal Blade", 1, "Add a random Attack into your Hand. It's free to play this turn.", "Skill")], 1, 0)[0],
      ["Infernal Blade"])
DIS = ("Dismantle", 1, "Deal 8 damage. If the enemy is Vulnerable, hits twice.", "Attack")
check("Dismantle after Bash", played([DIS, ("Bash", 2, "Deal 8 damage. Apply 2 Vulnerable.", "Attack")], 3, 0)[1].why[:7], "deal 32")
FLAME = parse("Gain 12 Block. Whenever you are attacked this turn, deal 4 damage back.", "Skill")
check("Flame Barrier needs no target", (FLAME.block, FLAME.damage, FLAME.needs_target), (12, 0, False))

# ---------- a big turn: a full hand, much energy and three enemies took minutes
import time  # noqa: E402

BIG = [("Dismantle", 1, "Deal 8 damage. If the enemy is Vulnerable, hits twice.", "Attack"), ("Inflame", 1, "Gain 3 Strength.", "Power"),
       ("Offering", 0, "Lose 6 HP. Gain 2 Energy. Draw 3 cards. Exhaust.", "Skill"), ("Taunt", 1, "Gain 7 Block. Apply 2 Vulnerable.", "Skill"),
       ("Bash", 2, "Deal 10 damage. Apply 3 Vulnerable.", "Attack"), ("Pommel Strike", 1, "Deal 10 damage. Draw 2 cards.", "Attack"),
       ("Thunderclap", 1, "Deal 7 damage. Apply 1 Vulnerable to ALL enemies.", "Attack"), ("Strike", 1, "Deal 9 damage.", "Attack"),
       ("Bully", 0, "Deal 4 damage.", "Attack"), ("Uppercut", 2, "Deal 13 damage. Apply 1 Weak. Apply 1 Vulnerable.", "Attack")]
t0 = time.time()
p = plan_turn(Combat(60, 80, 0, 6, 6, 3, hand(*BIG), [Enemy(100, 100, x, 0.7, 12, 1) for x in (0.6, 0.7, 0.8)]))
check("a full hand against three enemies is planned in seconds", (time.time() - t0 < 15, len(p.actions) >= 5), (True, True))
KILL = [("Pommel Strike", 1, "Deal 10 damage. Draw 2 cards.", "Attack"), ("Inflame", 1, "Gain 3 Strength.", "Power"),
        ("Tremble", 1, "Apply 3 Vulnerable. Exhaust.", "Skill"), ("Bully", 0, "Deal 4 damage.", "Attack"),
        ("Thunderclap", 1, "Deal 7 damage. Apply 1 Vulnerable to ALL enemies.", "Attack"),
        ("Uppercut", 2, "Deal 13 damage. Apply 1 Weak. Apply 1 Vulnerable.", "Attack"), ("Defend", 1, "Gain 5 Block.", "Skill")]
import stsbot.planner as planner  # noqa: E402

usual, scores = planner.WIDTH, []
for planner.WIDTH in (usual, 10 ** 9):
    scores.append(plan_turn(Combat(60, 80, 0, 4, 4, 3, hand(*KILL), [Enemy(56, 90, 0.6, 0.7, 18, 1), Enemy(34, 90, 0.8, 0.7, 1, 1)])).score)
planner.WIDTH = usual
check("a kill that takes several cards is still found", scores[0], scores[1])

print(f"test_planner: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
