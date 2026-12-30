# The bot's log

For programs that read along while the bot plays. The bot adds one JSON object per line to `logs/YYYYMMDD.jsonl` (UTF-8). Each new
record is written in one piece and at once, so a line that ends in a line break is complete.

- **The file's name is the day the bot was started.** After midnight it goes on in the same file; a restart begins the new day's.
- `null` means "not read" or "not certain". `0` is only written when 0 was read, or counted for certain.
- There are two sets of records. The **live records** (section 1) are made for following along. The **bot's own records** (section 2)
  are older; they are unchanged and stay as they are. Use one set for a subject, not both, or things are told twice.
- New fields and kinds may be added. Ignore those you do not know.
- `STSBOT_OFF=livelog` turns the live records off. They are written only while the bot plays, not in advise mode.

## 1. Live records

### On every live record

| Field | Meaning |
|---|---|
| `kind` | what the record is |
| `t` | local time to the second, as on the old records |
| `time_ms` | milliseconds since 1970 |
| `seq` | rises by 1 with each live record, also across restarts. Old records have none |
| `run_id` | the run, for example `20260105-201500`. After an update in the middle of a run, the run gets its id from then on |
| `fight_id` | `<run_id>-f03`; null outside fights |
| `act`, `floor` | null until read |
| `turn` | null outside fights |
| `hp`, `max_hp`, `gold` | as last read; null until read in this run |

The examples below leave these fields out, except in the first.

### decision_start, decision_made, decision_done

One decision in three steps with the same `decision_id`: when the options have been read (before the model is asked), when the pick is
known (before any click), and when the screen shows what came of it. A decision whose screen goes away without a pick has no
`decision_made`.

| `type` | `step` | What is decided |
|---|---|---|
| `card_play` | null | the next card, a potion, or `end turn` |
| `card_reward` | null | a card after a fight, or `skip` |
| `relic` | null | a chest, Neow, or an Ancient (`place` says which) |
| `event` | null; `upgrade` | an event's option; a card to upgrade outside a campfire |
| `shop` | null | everything to buy at once |
| `campfire` | null; `upgrade` | `rest`, `smith`, ...; then the card |
| `map` | `route`; `room` | the way through the act; then each room as it is entered |

`decision_start`: `options` is a list with `n` (from 1), `name`, `text` (null: not on screen or not read) and, by type:

- card plays: `what` (`card`, `potion`, `end_turn`), `upgraded`, `card_type`, `cost` (a number, `"X"` or null), `playable`; beside the
  options `energy`
- card rewards and upgrades: `upgraded`, `card_type`, `cost`
- shops: `ware` (`card`, `relic`, `potion`, `removal`), `upgraded`, `card_type`, `price`, `affordable`
- events: beside the options `title` and `story`; relics: `place`; routes: `why` a route is planned now

`upgraded` is true, false or null (could not be told). `name` ends in `+` for an upgraded card.

```json
{"kind": "decision_start", "t": "2026-01-05T20:31:07", "time_ms": 1767645067412, "seq": 412, "run_id": "20260105-201500", "fight_id": "20260105-201500-f03", "act": 1, "floor": 6, "turn": 2, "hp": 61, "max_hp": 80, "gold": 112, "decision_id": "20260105-201500-d0041", "type": "card_play", "step": null, "options": [{"n": 1, "name": "Strike+", "what": "card", "upgraded": true, "card_type": "Attack", "cost": 1, "text": "Deal 9 damage.", "playable": true}, {"n": 2, "name": "end turn", "what": "end_turn", "text": null}], "energy": 2}
```

`decision_made`: `pick` (a name from the options; in shops a list, empty for nothing), `reason` (one sentence), `source` (`llm`,
`simulator`, `rules`, `random`: who chose). Card plays add `target_id` and `target`; rooms add `pick_n`, the option's `n`, because
two rooms can have the same name. When the model gave no usable sentence, the reason is made from the card's facts.

```json
{"kind": "decision_made", "decision_id": "20260105-201500-d0041", "type": "card_play", "step": null, "pick": "Strike+", "target_id": "e1", "target": "Louse", "reason": "Strike+ kills the Louse before it attacks.", "source": "llm"}
```

`decision_done`: `ok` (true: it worked; false: it did not; null: nobody knows, for example because someone took the mouse), `pick`,
`happened` (a sentence), `changes` (`hp`, `max_hp`, `gold`, `deck`: `[before, after]`, only what changed), `tries` (how often the bot
tried). Shops add `bought`: `[{"name", "paid"}]`. A try that is repeated is not logged again; it counts in `tries`.

```json
{"kind": "decision_done", "decision_id": "20260105-201500-d0041", "type": "card_play", "step": null, "ok": true, "pick": "Strike+", "happened": "Strike+ was played: 9 damage to Louse, Louse died.", "changes": {}, "tries": 1}
```

### enemies

The enemies, whenever something about them or the player changed, before each decision. `id` stays the same for the whole fight.

- `enemies`: `id`, `name`, `hp`, `max_hp`, `block`, `statuses` (`[{"name", "amount"}]`; name null: an icon that
  is not known; amount null: it is there by the
  bot's count or was a turn ago, but its number was not read), `intent`
- `intent`: `type` (`attack`, `buff`, `debuff`, `defend`, `status`, `summon`, `heal`, `sleep`, `stun`, `other`: no attack; null: not
  known), `all` (every part, if it does several things), `damage` for each hit, `hits`, `move` (its name, if certain). `damage` is
  null for an attack whose number was not read
- `gone`: those no longer there: `id`, `name`, `died` (null: out of sight, not certain)
- `player`: `block`, `energy`, `statuses`
- `fight_type`: `normal`, `elite` or `boss`

```json
{"kind": "enemies", "fight_type": "normal", "enemies": [{"id": "e1", "name": "Louse", "hp": 9, "max_hp": 15, "block": 0, "statuses": [{"name": "Vulnerable", "amount": 2}], "intent": {"type": "attack", "all": ["attack"], "damage": 6, "hits": 2, "move": null}}], "gone": [], "player": {"block": 5, "energy": 2, "statuses": []}}
```

### card_result

What a card or potion did, at the next look at the fight. `card` or `potion` (the other is null), `upgraded`, `target_id`,
`decision_id`, `enemies` (each with `damage` = `hp_lost` + `block_lost`, then `hp`, `block`, `died`), `died` (`[{"id", "name"}]`),
`other_effects` (true: the card itself deals no damage, so something it set off did, such as Hellraiser playing a Strike
that was drawn; null: more damage than its text says, and why is not known), `not_seen` (ids of enemies that were out of sight), `block_gained`, `hp_lost`. For an enemy that died, `damage` is what it had left.

```json
{"kind": "card_result", "decision_id": "20260105-201500-d0041", "card": "Strike+", "upgraded": true, "potion": null, "target_id": "e1", "enemies": [{"id": "e1", "name": "Louse", "damage": 9, "hp_lost": 9, "block_lost": 0, "hp": 0, "block": 0, "died": true}], "other_effects": false, "died": [{"id": "e1", "name": "Louse"}], "not_seen": [], "block_gained": 0, "hp_lost": 0}
```

### damage_taken

HP the player lost. `amount`; `during` (`enemy turn`, `own turn`, `card <name>`, `potion <name>`); `sources`:
`[{"kind": "enemy" | "card" | "potion" | "effect", "id", "name", "damage"}]`; `sure`.

- `sure` true: what the sources were about to do adds up to the HP lost. A source's `damage` is null if block makes the split unclear.
- `sure` false: the sources are only those that may have done it. An empty list: nothing is known.
- `at_least` true: it may have been more: the blow that killed, or a loss first seen after the fight, when a relic such as Burning Blood
  may have healed some of it already.

```json
{"kind": "damage_taken", "amount": 7, "at_least": false, "during": "enemy turn", "sure": true, "sources": [{"kind": "enemy", "id": "e2", "name": "Jaw Worm", "damage": 7}]}
```

### piles

`draw`, `discard`, `exhaust` and `hand`: numbers of cards. Read beside the game, so it can come just after the `decision_start` it
belongs to. Written once per change of the picture. `sure` false: a number is null, or a card is missing against the record before; it is
most likely still flying to its pile, and the next record has the right numbers.

```json
{"kind": "piles", "draw": 9, "discard": 4, "exhaust": 0, "hand": 5, "sure": true}
```

### fight_end

Once per fight. `result`: `won` (the rewards came up, or the run went on), `lost`, `abandoned` (the run was given up), `unknown`.
`how` (what it is known by), `turns`, `hp_lost` (all losses added up), `hp_lost_at_least` (true: it may have been more, see `damage_taken`), `hp_start`, `hp_end`, `enemies`, `was_stuck`. If the bot had been
stuck in the fight and the rewards were not seen, it is `unknown`, never `won`.

```json
{"kind": "fight_end", "result": "won", "how": "the rewards are on screen", "turns": 4, "hp_lost": 11, "hp_lost_at_least": false, "hp_start": 72, "hp_end": 61, "enemies": [{"id": "e1", "name": "Louse"}], "was_stuck": false}
```

### run_end, run_killer

`run_end`: once per run, however often the end screen is seen. `result` as for fights; `unknown` also for a run whose end the bot did not
see, written when the next one starts. `floor` is where it ended. `killed_by` (null unless lost): `name`, `kind`, `sure`, `possible`
(names, when it is not sure). `last_enemies`: those of the last fight. `text`: the end screen's words, if they were up already.

```json
{"kind": "run_end", "result": "lost", "killed_by": {"name": "Jaw Worm", "kind": "enemy", "sure": true, "possible": ["Jaw Worm"]}, "last_enemies": ["Jaw Worm"], "text": null}
```

`run_killer`: only if `run_end` could not be sure and the end screen names the enemy later.

```json
{"kind": "run_killer", "name": "Jaw Worm", "text": "A Jaw Worm made a meal of The Ironclad."}
```

### run_lessons

What the model learned from the run, once, after `run_end`. The model writes it, which can take a minute or two. `ok` false: it
gave no usable answer, and the other fields are null. No lessons are drawn from runs that were given up.

`won`, `build` (the deck type the run had settled on; null: none), `summary`, `mistakes`, `what_worked`, `lessons`, `corrections`
(statements that did not fit the log and were changed or dropped), and `rules`: the lists the bot follows from now on, the general one
(`build` null) and that of the run's deck type, each with `rules`, `permanent` (those of them that later reviews can no longer change),
`added` and `dropped`.

```json
{"kind": "run_lessons", "ok": true, "won": false, "build": "Strength", "summary": "The deck hit hard but could not block.", "mistakes": ["Skipped every block card in act 1."], "what_worked": ["Killing the smallest enemy first."], "lessons": ["Take one good block card before the first elite."], "corrections": [], "rules": [{"build": null, "rules": ["Rest below half HP."], "permanent": ["Rest below half HP."], "added": [], "dropped": []}, {"build": "Strength", "rules": ["Take one good block card before the first elite."], "permanent": [], "added": ["Take one good block card before the first elite."], "dropped": []}]}
```

### stuck_start, stuck_end

One pair for each time the bot is stuck, whatever it tries in between. `stuck_start`: `screen`, `last_action`, `tries` so far, `why`
(what was noticed), `likely_cause` (a guess from the screen), `text` (words on the screen). `stuck_end`: `recovered`, `how` (null: not
known), `screen`, `tries` in all, `seconds`, `why` as at the start.

```json
{"kind": "stuck_start", "screen": "combat", "last_action": "ended the turn", "tries": 3, "why": "turn 4 does not end", "likely_cause": "Something lies over the fight, so the click on End Turn does not reach the button.", "text": "End Turn 4"}
{"kind": "stuck_end", "recovered": true, "how": "pressed Confirm", "screen": "combat", "tries": 5, "seconds": 41.2, "why": "turn 4 does not end"}
```

### log_error

A fault in the live records themselves, once per kind of fault. The bot plays on. `where`, `error`.

```json
{"kind": "log_error", "where": "details", "error": "KeyError: 'name'"}
```

## 2. The bot's own records

All have `kind` and `t`. `source` is who decided (`llm`, `llm plan`: a later card of the same plan, `simulator`, `rules`), `play` whether the
bot was playing (false: only advising).

### Fights

| Kind | Fields | Example (without `t`) |
|---|---|---|
| `combat` | `floor`, `state` (everything read, as text), `plan` (the simulator's), `score`, `cards` (name to text), `play` | `{"kind": "combat", "floor": 6, "state": "turn 2  HP 61/80 block 0  energy 2/3  hand [Strike(1)]  enemies [9/15 intent 12=6x2]", "plan": "Strike -> enemy 1, end turn (deal 6, kill 0, take 12 of 12)", "score": 3.5, "cards": {"Strike": "Deal 6 damage."}, "play": true}` |
| `llm_fight` | `choice`, `reason`, `source`, `enemies` (names); unless it is a later card of a plan also `seconds`, `error`, `thinking`, `gave_up`, `prompt_tokens`, `wrote`, `first`, `load`, `asked`, `thought`, `sure` and what the simulator made of it: `sim`, `same`, `lead`, `tries`, `behind`, `potion`, `asks` | `{"kind": "llm_fight", "choice": "Strike -> enemy 1", "reason": "It dies.", "source": "llm plan", "enemies": ["Louse"]}` |
| `lookahead` | `turn`, `plan`, `instead_of`, `seconds` | `{"kind": "lookahead", "turn": 2, "plan": "Defend, end turn", "instead_of": "Strike -> enemy 1, end turn", "seconds": 0.4}` |
| `timing` | `read`, `details`, `think`, `play` (seconds), `split` (for each: seconds of reading, reads, seconds of waiting) | `{"kind": "timing", "read": 1.4, "details": 2.2, "think": 3.1, "play": 2.6, "split": {"read": [1.1, 1, 0.2]}}` |
| `turn_over` | `turn`, `state` | `{"kind": "turn_over", "turn": 2, "state": "turn 2  HP 61/80 block 5  energy 0/3 ..."}` |
| `play_failed` | `card`, `turn` | `{"kind": "play_failed", "card": "Bash", "turn": 2}` |
| `llm_potion` | `choice`, `source`, `turn`, `seconds`, `error`, `prompt_tokens`, `wrote`, `first`, `enemies` and the simulator's fields of `llm_fight` | `{"kind": "llm_potion", "choice": "Fire Potion", "source": "llm", "turn": 1, "seconds": 2.0, "error": "", "enemies": ["Louse"]}` |
| `potion` | `potion`, `text`, `why`, `target` (from 0, or null), `source`, `turn`, `fight`, `hp` | `{"kind": "potion", "potion": "Fire Potion", "text": "Deal 20 damage.", "why": "It kills.", "target": 0, "source": "llm", "turn": 1, "fight": "elite", "hp": 50}` |
| `potion_failed` | `potion` | `{"kind": "potion_failed", "potion": "Fire Potion"}` |
| `fight_choice` | `cards`, `pick`, `source`, `reason` | `{"kind": "fight_choice", "cards": ["Anger", "Clash", "Bash"], "pick": "Bash", "source": "llm", "reason": "It hits hardest."}` |
| `pile_pick` | `prompt`, `cards`, `pick`, `source`, `reason` | `{"kind": "pile_pick", "prompt": "Choose a card to put on top of your Draw Pile.", "cards": ["Strike", "Bash"], "pick": "Bash", "source": "llm", "reason": "It is needed next turn."}` |
| `hand_prompt` | `action`, `picks`, `play` | `{"kind": "hand_prompt", "action": "exhaust", "picks": ["Strike"], "play": true}` |
| `notes` | `fight` (a line on the fight that ended), `run` (the run's notes so far) | `{"kind": "notes", "fight": "Floor 6, Louse: lost 11 HP in 4 turns", "run": ["..."]}` |

### Checks of what was read in a fight

| Kind | Fields | Example (without `t`) |
|---|---|---|
| `intents` | `what`, `turn`, `used`; `number`, `tooltip`, `text`, `seconds` or `found`, `seconds` | `{"kind": "intents", "what": "attack", "turn": 2, "number": [6, 2], "used": true}` |
| `intent_unclear` | `number`, `red`, `first`, `second`, `attack`, `counted` | `{"kind": "intent_unclear", "number": 1, "red": false, "first": "...", "second": "...", "attack": null, "counted": 0}` |
| `intent_shield` | `number`, `tooltip` | `{"kind": "intent_shield", "number": 3, "tooltip": "..."}` |
| `intent_other` | `turn`, `number`, `red`, `tooltip` | `{"kind": "intent_other", "turn": 2, "number": 3, "red": false, "tooltip": "..."}` |
| `look_again` | `turn`, `tooltip`, `attack`, `two` | `{"kind": "look_again", "turn": 2, "tooltip": "...", "attack": true, "two": false}` |
| `doubt` | `turn`, `enemy`, `move`, `source`, `expected`, `found`, `read` | `{"kind": "doubt", "turn": 2, "enemy": "Louse", "move": "Bite", "source": "moves", "expected": 6, "found": null, "read": 0}` |
| `wrong_text` | `card`, `read` (another card's text lay over it; its own text is used) | `{"kind": "wrong_text", "card": "Anger", "read": "0 Anger Whenever a Exhaust draw 1 c"}` |
| `lost_digit` | `where`, `turn`, `read`, `counted`, `text`; `enemy` | `{"kind": "lost_digit", "where": "moves", "turn": 3, "enemy": "Louse", "read": 1, "counted": 11, "text": ""}` |
| `no_attack` | `turn`, `enemy`, `move`, `read`, `text`: a number was read, but the enemy is sure to do something else | `{"kind": "no_attack", "turn": 6, "enemy": "Terror Eel", "move": "TERROR", "read": 9, "text": ""}` |
| `block_counted` | `turn`, `read`, `block` | `{"kind": "block_counted", "turn": 2, "read": 0, "block": 5}` |
| `digits` | `turn`, `seconds`; `twice`, `plain`, `checked`, or `nothing`, or `error` (only with the switch `digits`) | `{"kind": "digits", "turn": 2, "seconds": 0.1, "nothing": true}` |

### Rewards, rooms, shops

| Kind | Fields | Example (without `t`) |
|---|---|---|
| `llm_pick` | `pick`, `build`, `committed_at` (floor or null), `reason`, `source` | `{"kind": "llm_pick", "pick": "Anger", "build": "flexible", "committed_at": null, "reason": "It is free.", "source": "llm"}` |
| `card_choice` | `offers` (`name`, `cost`, `kind`, `text`, `x`, `y`), `values`, `bar`, `pick`, `why`, `deck`, `floor`, `play` | `{"kind": "card_choice", "offers": [{"name": "Anger", "cost": 0, "kind": "Attack", "text": "Deal 6 damage.", "x": 0.3, "y": 0.44}], "values": [5.5], "bar": 4.0, "pick": "Anger", "why": "llm: take Anger (It is free.)", "deck": 12, "floor": 6, "play": true}` |
| `potion_swap` | `new`, `text`, `held`, `source`, `reason`, `out`, `floor` | `{"kind": "potion_swap", "new": "Fire Potion", "text": "Deal 20 damage.", "held": ["Block Potion"], "source": "llm", "reason": "Damage is missing.", "out": "Block Potion", "floor": 8}` |
| `treasure` | `step`: `open`; or `relic` with `relics`, `pick`, `reason`, `source`, `build` | `{"kind": "treasure", "step": "open"}` |
| `neow` | `options`, `values`, `pick`, `play` | `{"kind": "neow", "options": ["Large Capsule: Obtain 2 random Relics."], "values": [6], "pick": "Large Capsule", "play": true}` |
| `ancient` | `relics`, `pick`, `reason`, `source`, `build` | `{"kind": "ancient", "relics": ["Pael's Wing"], "pick": "Pael's Wing", "reason": "the only relic", "source": "rules", "build": "flexible"}` |
| `pack` | `packs`, `worth`, `pick` (from 1) | `{"kind": "pack", "packs": [["Anger"], ["Clash"]], "worth": [9.0, 7.5], "pick": 1}` |
| `event` | `title`, `story`, `options`, `values`, `pick`, `source`, `reason`, `play` | `{"kind": "event", "title": "Old Well", "story": "...", "options": ["Leave: "], "values": [0], "pick": "Leave", "source": "rules", "reason": "", "play": true}` |
| `campfire` | `options`, `pick`, `hp`, `max_hp`, `play`, `card`, `why` | `{"kind": "campfire", "options": ["rest", "smith"], "pick": "rest", "hp": 40, "max_hp": 80, "play": true, "card": null, "why": "under 75%: heal"}` |
| `upgrade` | `card`, `score`, `why`, `play` | `{"kind": "upgrade", "card": "Bash", "score": 8.0, "why": "...", "play": true}` |
| `remove` | `card`, `why`, `play` | `{"kind": "remove", "card": "Strike", "why": "...", "play": true}` |
| `deck_select` | `prompt`, `effect`, `pick`, `source`, `reason` | `{"kind": "deck_select", "prompt": "Choose a card to Enchant.", "effect": "...", "pick": "Defend", "source": "llm", "reason": "..."}` |
| `many_select` | `prompt`, `picks` | `{"kind": "many_select", "prompt": "Choose 2 cards to Remove.", "picks": ["Strike", "Strike"]}` |
| `shop` | `floor`, `gold`, `offered`, `buys`, `why` | `{"kind": "shop", "floor": 4, "gold": 109, "offered": [], "buys": [], "why": "rules: nothing worth it"}` |
| `bought` | `ware`, `name`, `paid`, `gold` (left) | `{"kind": "bought", "ware": "potion", "name": "Fire Potion", "paid": 49, "gold": 60}` |
| `shop_left` | `name`, `price`, `read`, `gold` | `{"kind": "shop_left", "name": "Anger", "price": 50, "read": "not there", "gold": 109}` |
| `shop_failed` | `name`, `price`, `gold` | `{"kind": "shop_failed", "name": "Anger", "price": 50, "gold": 109}` |

### The map

| Kind | Fields | Example (without `t`) |
|---|---|---|
| `route` | `act`, `why`, `routes` (texts), `pick` (from 1), `reason`, `source` | `{"kind": "route", "act": 1, "why": "a fresh act map", "routes": ["enemy > rest"], "pick": 1, "reason": "...", "source": "llm"}` |
| `map` | `choice`, `play`; `reachable`, `why`, `score`, `mark` | `{"kind": "map", "choice": "boss", "play": true}` |
| `route_unreachable` | `planned`, `offset`, `rooms` | `{"kind": "route_unreachable", "planned": {"kind": "enemy", "x": 0.5, "y": 0.4}, "offset": 0.0, "rooms": []}` |
| `boss` | `act`, `boss`, `text` | `{"kind": "boss", "act": 1, "boss": "Waterfall Giant", "text": "..."}` |
| `relics` | `relics` | `{"kind": "relics", "relics": ["Burning Blood"]}` |
| `relic_unread` | `text` | `{"kind": "relic_unread", "text": "..."}` |
| `deck_sync` | `read`, `screen_count`, `tracked` | `{"kind": "deck_sync", "read": ["Strike"], "screen_count": 1, "tracked": 2}` |
| `drawing` | `picture`, `strokes`, `floor` | `{"kind": "drawing", "picture": "cat.png", "strokes": 40, "floor": 0}` |

### The run and the bot

| Kind | Fields | Example (without `t`) |
|---|---|---|
| `new_run` | `ascension`, `version`, `off` (switches that are off) | `{"kind": "new_run", "ascension": "0", "version": "6576084", "off": ["boss"]}` |
| `game_over` | `floor`, `hp`, `deck`, `won`, `version`, `off`. It can come more than once for a run: use `run_end` | `{"kind": "game_over", "floor": 17, "hp": 0, "deck": 18, "won": false, "version": "6576084", "off": ["boss"]}` |
| `given_up` | `why`, `floor`, `folder` | `{"kind": "given_up", "why": "stuck for 15 minutes", "floor": 9, "folder": "20260105_203000"}` |
| `stuck` | `why` | `{"kind": "stuck", "why": "the unknown screen has not changed for 13 s"}` |
| `unknown_screen` | `shot`, `text` | `{"kind": "unknown_screen", "shot": "unknown_20260105_203000.png", "text": "..."}` |
| `pause` | `reason` | `{"kind": "pause", "reason": "game is not the window in front"}` |
| `resume` | | `{"kind": "resume"}` |
| `stop` | `reason`; `left_at`, `now` or `floor` | `{"kind": "stop", "reason": "pointer moved", "left_at": [100, 200], "now": [300, 200]}` |
| `solo_lost` | `why` | `{"kind": "solo_lost", "why": "..."}` |
| `note` | `note` | `{"kind": "note", "note": "deck count on screen is 18, tracked deck has 17"}` |

## 3. data/llm_live.json

The question the model is answering now, for the dashboard. It is unchanged: replaced as a whole while the model writes, at most every
0.3 seconds. `kind` (what is asked), `started`, `prompt`, `text` (the answer so far), `done`, `seconds`, `error`.

```json
{"kind": "fight", "started": "20:31:07", "prompt": "...", "text": "{\"plan\": [", "done": false, "seconds": 1.2, "error": ""}
```

## 4. What the screen does not tell reliably

| Value | Why | In the log |
|---|---|---|
| Block and status numbers | small digits; block is sometimes shown but not read | null when the bar shows block without a readable number. A wrong digit cannot be told apart from a right one |
| Numbers the bot puts right by counting: turn, block, statuses | it counts on where a number was missed, or seems wrong | null when the count differs from what was read, so `turn` can be null in a fight |
| Whether a chosen card came into the deck | the deck's number of cards is not read on every screen | `ok` null when it was not read again soon after |
| Status names | icons only; the name needs a tooltip | `name` null |
| An enemy's intent | damage numbers, other enemies or effects can cover it | null; never the number the bot itself assumes |
| Who hurt the player, and how much each | the game shows only the HP that is left | `sure` false or a `damage` of null |
| HP lost and healed in one step | only the sum is visible | the loss looks smaller than it was, or is missing |
| Damage beyond an enemy's last HP | not shown | `damage` is what it had left |
| An enemy that vanishes | dead, or hidden for a moment | `died` null, unless the damage or a second look settles it |
| Piles while cards are flying | the number changes a moment later | `sure` false, and can be one off; null when covered |
| An upgraded card in the deck list at a campfire | names on that list are only told by their `+` | `upgraded` null |
| Campfire texts, and shop goods that are too dear | the game shows them only under the mouse, and the bot does not go there | `text` or `name` null |
| What killed the player | the end screen names it only on its second page, and not always | `sure` false with `possible`; `run_killer` later |
| A run given up by hand | its end screen looks like a death | `abandoned` only if the pause menu came right before it |
