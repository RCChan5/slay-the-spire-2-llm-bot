# Moving StsBot to a Mac

**Read this first: the Mac code is written but has not played the game yet.** Finding the window, taking its
picture and moving the mouse now have a Mac version, tested without the game only. Go through section 4 in order
before you let it play.

## What is in the package

| Folder | What it is |
|---|---|
| `.git` | The full history, linked to the public GitHub repo |
| `stsbot`, `tests`, `tools`, `docs` | The code |
| `context` | Your build guides, card, monster and relic data, learned rules (not on GitHub) |
| `data` | Settings, the current run, saved status icons, LLM history |
| `images`, `models` | Pictures for the map, and the background-removal model |
| `logs`, `shots` | Run logs and screenshots (the screenshots are needed to check the screen reading) |

Left out: `.venv` (Windows programs, no use on a Mac), `__pycache__`, and a stray file called `nul`.

**Do not push the branch `backup-before-publish`.** It still holds the context files that were removed from the
public history. Pushing `main` is fine.

## 1. Set up

Install Python 3.12, git and [Ollama](https://ollama.com), then in Terminal:

```
git clone https://github.com/RCChan5/slay-the-spire-2-llm-bot ~/stsbot-mac
cd ~/stsbot-mac
cp -R ~/stsbot/{context,data,images,models,logs,shots} .
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
ollama pull qwen3:14b
ollama pull qwen3-vl:8b-instruct
```

- The copy from the PC in `~/stsbot` has the Windows-only code. The lines above get the new code next to it and copy
  your own files over; `~/stsbot` stays as it is.
- On a Mac `requirements.txt` installs `rapidocr` instead of PaddleOCR, and `pyobjc`, which gives Python the Mac's window, screen and mouse functions.
- `qwen3:14b` makes the decisions. `qwen3-vl:8b-instruct` can read pictures (see the unstick note below).
- The `.cmd` files are Windows launchers and do nothing on a Mac. Use `python -m tools.start` instead (the same
  thing: dashboard, Ollama check, then the bot) and `python -m tools.stop`. The separate `gui_dashboard` also needs
  Tk, which Homebrew's Python leaves out: `brew install python-tk@3.12`.

## 2. Check what already works

```
python -m tests.test_platform
python -m tests.test_planner
python -m tests.test_brain
python -m tests.test_pathplan
python -m tests.test_review
python -m tests.test_fights
```

## 3. How the Mac version works

The Windows code is unchanged in what it does; each system has its own file and the rest of the bot does not know
which one it runs on.

| Part | On Windows | On a Mac |
|---|---|---|
| Game window, picture, bring to front | `stsbot/window_win.py` | `stsbot/window_mac.py`: Quartz window list, `NSWorkspace` |
| Mouse, wheel, keys | `stsbot/inputs_win.py` (`SendInput`) | `stsbot/inputs_mac.py` (`CGEvent`) |
| One bot at a time (`bot.py`) | Named lock | Locked file `~/.stsbot.lock` |
| Text reading (`ocr.py`) | PaddleOCR on the GPU | `rapidocr` on the CPU, and `ocr_digits.py` |
| Ding (`ding.py`) | Windows Ding | Glass, through `afplay` |
| Find and stop the bot (dashboards, `tools/stop.py`) | PowerShell | `stsbot/procs.py` (`psutil`) |

The game is found by name: "Slay the Spire 2" or "SlayTheSpire2", whatever the spaces and capitals, as the app's
name, its `.app` or its program file. The exact name on a Mac has not been checked against the installed game. If
`tools.snap` says the game is not running while it is, look its name up in Activity Monitor and put it in
`GAME_NAME` in `window_mac.py` (small letters and digits only).

Things to watch for:

- **Permissions.** macOS blocks screen pictures and mouse control until Terminal (or the app that runs the bot) is
  allowed under System Settings > Privacy & Security > Screen Recording, and > Accessibility. Restart it afterwards.
  The bot stops with a message naming the one that is missing.
- **Retina screens.** Screen pictures come in real pixels, but the mouse moves in points (often half as many). The
  bot keeps the window in points and turns everything it reads into fractions of the picture, so the two never mix.
  Pictures wider than 2560 pixels are shrunk to that.
- **16:9 only.** Every button position was measured in a 16:9 game window at 2560x1440. Mac screens are usually
  taller, so run the game in a 16:9 window or on a 16:9 monitor. The title bar is left out of the picture.
- **Run one OCR program at a time.** Eight PaddleOCR programs were probably running at once when a 96 GB Mac Studio
  ran out of memory and restarted (2026-12-22). The bot itself runs one.
- **OCR.** PaddleOCR takes about 11.5 s a screen on an M5 Ultra's CPU, so the Mac uses a smaller model of the same
  family (`rapidocr`, about 0.3 s) plus a second look at small crops for card costs, block, intents and status
  stacks (`ocr_digits.py`): 0.7 s for a fight with four enemies, 1.7 GB of memory. On 24 saved fights it reads 167
  of 173 numbers, misses 6 and gets none wrong; shrunk to 1920x1080 it gets one wrong, a block of 23 read as 3.
  `python -m tests.test_fights` (`--small` for 1920x1080) repeats that. That speed decides how fast each
  turn is.
- **Unstick.** The unstick step sends a screenshot to the selected model if Ollama says it can read pictures.
  `qwen3:14b` cannot, so with it selected that step uses `qwen3-vl:8b-instruct`: keep both pulled. If it is missing,
  the bot's log says to run `ollama pull qwen3-vl:8b-instruct`.

## 4. First try with the game

Open the game in a 16:9 window (2560x1440 pixels is what everything was measured at; on a 1920x1080 screen use
full screen, which has not been tried), with Terminal beside it and not over it: the bot sees what
is on the screen. Do these in order and stop at the first one that is off.

1. `python -m tools.snap first`: macOS asks for Screen Recording the first time; allow Terminal, restart it, run it
   again. `shots/first.png` must show the whole game picture with no title bar and nothing cut off.
2. `python -m tools.ocrdump shots/first.png`: the texts are right, and note the time.
3. `python -m tests.test_screen`: checks the screen reading on the saved screenshots.
4. `python -m tools.poke front`: the game comes to the front and it prints `in front: True`.
5. `python -m tools.poke front && python -m tools.poke click 0.886 0.035 map` during a run: macOS asks for Accessibility the first time. The click
   must land on the map icon at the top right.
6. `python -m tools.routetest`, with the map open: the wheel must scroll the right way, and the route is drawn in red.
7. `python -m stsbot` in a fight: it only prints what it would play. Compare that with the screen.
8. `python -m stsbot --play --turns 1`, and move the mouse to check that it pauses. Then longer.

## Not finished on Windows either

- Shops: the bot walks in and out without buying. `--capture-shop` saves screenshots of the next shop to build it from.
