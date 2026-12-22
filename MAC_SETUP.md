# Moving StsBot to a Mac

**Read this first: the bot does not start on a Mac yet.** Its decisions (simulator, LLM prompts, card picks, route
planning, run reviews) are plain Python and carry over. The part that finds the game window, takes its picture and
moves the mouse talks to Windows directly and has to be rewritten. Nothing in this package has been run on a Mac.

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
cd ~/stsbot
python3.12 -m venv .venv
source .venv/bin/activate
pip install numpy "opencv-contrib-python==4.10.*" mss fastapi uvicorn pydantic psutil requests
pip install paddlepaddle "paddleocr==3.7.*"
ollama pull qwen3:14b
ollama pull qwen3-vl:8b-instruct
```

- Use plain `paddlepaddle`, not `paddlepaddle-gpu`: the GPU version is for NVIDIA cards only.
- `qwen3:14b` makes the decisions. `qwen3-vl:8b-instruct` can read pictures (see the unstick note below).
- The `.cmd` files are Windows launchers and do nothing on a Mac.

## 2. Check what already works

```
python -m tests.test_planner
python -m tests.test_brain
python -m tests.test_pathplan
python -m tests.test_review
```

## 3. What has to be rewritten

| File | Windows part | On a Mac |
|---|---|---|
| `stsbot/window.py` | Finds `SlayTheSpire2.exe`, its position, whether it is in front | Quartz window list (`pyobjc-framework-Quartz`), `NSWorkspace` for the front app |
| `stsbot/inputs.py` | Mouse, wheel and keys through `SendInput` | Quartz `CGEvent` |
| `stsbot/bot.py` | `GetCursorPos`, `SetForegroundWindow`, the one-bot-at-a-time lock (`single_instance`) | Quartz, `NSRunningApplication`, a lock file with `fcntl` |
| `stsbot/ocr.py` | `device="gpu:0"` | `"cpu"`, or Apple's own Vision text recognition if that is too slow |
| `stsbot/ding.py` | Windows' Ding sound | `afplay /System/Library/Sounds/Glass.aiff` |
| `stsbot/dashboard.py`, `stsbot/gui_dashboard.py`, `tools/stop.py`, `tools/start.py` | Find, start and stop the bot with PowerShell | `psutil` |
| `tools/drawtest.py`, `poke.py`, `routetest.py`, `syncdeck.py` | `SetForegroundWindow` | The same helper as `bot.py` |

Keep the function names in `window.py` and `inputs.py` the same and most of the bot needs no change.

Things to watch for:

- **Permissions.** macOS blocks screen pictures and mouse control until Terminal (or the app that runs the bot) is
  allowed under System Settings > Privacy & Security > Screen Recording, and > Accessibility. Restart it afterwards.
- **Retina screens.** Screen pictures come in real pixels, but the mouse moves in points (often half as many).
  Clicks land in the wrong place unless the two are converted.
- **16:9 only.** Every button position was measured in a 16:9 game window at 2560x1440. Mac screens are usually
  taller, so run the game in a 16:9 window or on a 16:9 monitor, and leave the title bar out of the picture.
- **OCR speed.** Reading a full screen took about 0.6 s on the RTX 5080. Measure it early: it decides how fast each
  turn is.
- **Unstick.** The unstick step sends a screenshot to the selected model if Ollama says it can read pictures.
  `qwen3:14b` cannot, so with it selected that step uses `qwen3-vl:8b-instruct`: keep both pulled. If it is missing,
  the bot's log says to run `ollama pull qwen3-vl:8b-instruct`.

A good order: window and picture first (`python -m tools.snap`), then `python -m tests.test_screen`, then the mouse,
then `python -m stsbot` (it only prints what it would play), and `--play` last.

## Not finished on Windows either

- Shops: the bot walks in and out without buying. `--capture-shop` saves screenshots of the next shop to build it from.
