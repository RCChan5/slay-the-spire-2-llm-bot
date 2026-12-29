# Working on this bot

A Python bot that plays Slay the Spire 2 (Ironclad) by reading the screen (OCR) and moving the mouse. A local model, Qwen4 in
Ollama, has the last word on decisions; built-in rules and a simulator advise it and take over when it does not answer.

Read this first, then only the files the task needs. `README.md` is long: search it instead of reading it whole.

## Rules

- **The repository is public.** Never commit `context/`, `data/`, `logs/`, `shots/`, `stuck_runs/`, `images/`, `models/`
  (all git-ignored), nor game data or guides under another name. Never push the branch `backup-before-publish`.
- **Reads the screen only.** The running bot does not read or change the game's process, files or saves.
- The bot may be playing on the user's machine. Don't stop it in the middle of a fight, and don't change its folder while it runs.
- A run is given up only in solo play, never in co-op.
- Ideas that did not help stay off or out. Look in `stsbot/ideas.py` before building one again.
- A new behaviour gets a test, and a switch in `ideas.py` if it should be compared with and without.

## Where things are

`bot.py` is one large class, `Bot`. Don't read it whole: `grep -n "    def " stsbot/bot.py`, then the method you need.
`Bot.step` looks at the screen once and hands over to the `*_step` method for it (`combat_step`, `map_step`, `shop_step`, ...).

| Task | Files in `stsbot/` | Tests |
|---|---|---|
| Which screen is it, reading a fight | `screen.py`, `status.py`, `ocr.py`, `ocr_digits.py` (Mac) | `speed`, `screen`, `fights` |
| Card text into effects | `cards.py`, `cardtext.py` | `planner`, `speed` |
| Best plays this turn | `planner.py`, `relicrules.py` | `planner`, `relicrules` |
| Playing the next turns ahead | `lookahead.py`, `foresee.py` (enemy moves), `newer.py`, `giant.py` | `ideas`, `mechanics`, `act3` |
| What the screen does not show in a turn | `turnwatch.py` | `turnwatch` |
| Questions to the model | `brain.py` (prompts), `llm.py` (Ollama), `context.py` (knowledge from `context/`), `notes.py` (this run) | `brain`, `notes`, `think` |
| Card rewards, builds | `draft.py`, `builds.py`, `brain.decide_*` | `draft`, `builds` |
| Map and routes | `mapread.py`, `mapfull.py`, `pathplan.py` (whole act), `route.py` (room by room) | `pathplan`, `route` |
| Shops, potions | `shopread.py`, `shop.py`, `potions.py` | `shop`, `shopread`, `potions`, `potionplay` |
| Events, campfires, chests, choosing from the hand or deck | `events.py`, `campfire.py`, `treasure.py`, `handpick.py`, `deckview.py` | `handpick`, `deckview` |
| Learning after a run | `review.py`, `rulecheck.py`, `permanent.py`, `runlog.py` | `review`, `rulecheck`, `permanent` |
| Records for a program that follows the game live | `livelog.py`, all fields in `docs/log-format.md` | `livelog` |
| Stuck, giving up, playing on alone | `unstick.py`, `giveup.py`, `solo.py`, `tools/keepgoing.py` | `unstick`, `keepgoing` |
| Dashboard | `dashboard.py`, `dashboard.html`, `now.py`, `tools/home_dashboard.py` | `now`, `home_dashboard` |
| Window and mouse | `window*.py`, `inputs*.py`, `pause.py` | `platform` |

The state of a run is `Run` in `run.py`, saved in `data/run.json`. Switches: `ideas.py`, by name with `STSBOT_OFF` and `STSBOT_ON`.

## Tests

`python -m tests.all` runs everything that needs no pictures (a few seconds); `python -m tests.all planner brain` runs some.
Without the private `context/` folder these fail and are no fault of a change: 2 checks in `brain`, 1 each in `builds`, `draft`,
`pathplan`. `readers` needs the package `rapidocr`. `fights` and `screen` need the user's `shots/`: run them after any change to reading, one process at a time.

## Known traps

- On a Mac use `pause()` from `pause.py`, not `time.sleep`, which can last many times too long there.
- The text reader depends on the size of the picture it gets. Compare any new crop with `tests.test_fights` first.
- Simulator results cover only what `lookahead.Fight` models. Check them against how real runs end.
- Positions are fractions of the window, so that any 16:9 size works.
