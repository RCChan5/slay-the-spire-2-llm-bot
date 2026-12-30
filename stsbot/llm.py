"""The local LLM (Ollama on this PC) that makes fight and card-pick decisions. Answers are JSON.

    ask(system, user) -> dict | None        # None on timeout, connection failure or unreadable JSON
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OLLAMA = "http://127.0.0.1:11434/api/chat"
OLLAMA_SHOW = "http://127.0.0.1:11434/api/show"
# Qwen4 is the only model the bot uses (user's choice, 2026-12-22), in the build made for this computer.
MAC_MODEL = "qwen4:35b-a3b-nvfp4"  # Ollama's Mac (MLX) build
PC_MODEL = "qwen4:35b-a3b-q4_K_M"  # the same model for other computers; not tried with the bot yet
MODEL = MAC_MODEL if sys.platform == "darwin" else PC_MODEL
THINK = {MAC_MODEL: "low", PC_MODEL: "low"}  # think a little first (better answers, still fast enough on the Mac)
THINK_TOKENS = 7000  # extra room for them: thinking counts towards num_predict. It was 2600 with the 20 s limit
REVIEW_THINK = 2600  # the same for a run review, whose question is long
TIMEOUT = 60.0  # seconds, the hard stop (the user's choice, 2026-12-23; it was 20)
SLOW = 20.0  # an answer that took longer is mentioned in the log
REVIEW_TIMEOUT = 120.0  # a run review writes much more
# Elite and boss fights, card picks and routes can get more thought: ask(..., careful=True). Tried at the user's request
# and set aside on 2026-12-22: on 48 scored questions (tools/thinkeval.py) its answers were no better, and slower.
# If it is not done in time, the question is asked again with light thinking, after a line in the log: the dashboard
# (now.py) calls 90 s without one stuck.
CAREFUL_FOR = ()  # any of "fight" (elites, bosses), "pick", "route"; () is light thinking everywhere
CAREFUL_THINK = "high"  # Qwen4's own default level; Ollama 0.40.21 treats "medium" the same
CAREFUL_TOKENS = 7000
CAREFUL_TIMEOUT = 45.0
# Without thinking: what Qwen4's makers recommend for it (recipes.vllm.ai/Qwen/Qwen4-35B-A3B). On 30 easier fight questions
# (tools/ideasbench.py --settings, 2026-12-23) 0.9 s instead of 4.4 s, and no worse. Used with the switches "quick", "quickeasy".
QUICK = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5}
# One window size for every question: another size would make Ollama load the model again.
OPTIONS = {"temperature": 0.2, "num_ctx": 16384, "num_predict": 400}

last = {"seconds": 0.0, "error": "", "raw": "", "tokens": 0,  # the last call, for the log; tokens: the question's length
        "think": "", "gave_up": False,  # how it thought, and whether careful thinking ran out of time or room
        "wrote": 0, "first": 0.0, "load": 0.0,  # tokens thought and answered, seconds to the first one, and to load the model
        "asked": 0, "thought": 0}  # characters of the question and of the thinking: known also when time ran out
tell = None  # a function for the log (Bot.say), called before each longer think, so the bot does not look stuck
busy = 0.0  # seconds spent waiting for the model so far: the screen does not change meanwhile, which is not "stuck"

# What the dashboard shows as the LLM thinks: the call in progress (its answer as it streams in) and
# the recent calls. Written to small files at most every LIVE_EVERY seconds, so the bot is not slowed.
DATA = Path(__file__).resolve().parent.parent / "data"
LIVE_FILE = DATA / "llm_live.json"
HISTORY_FILE = DATA / "llm_history.jsonl"
LIVE_EVERY = 0.3
HISTORY_KEEP = 60


def _write_live(entry: dict):
    try:
        DATA.mkdir(exist_ok=True)
        tmp = LIVE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(entry), encoding="utf-8")
        tmp.replace(LIVE_FILE)
    except OSError:
        pass  # the dashboard is only a view; never let it stop a decision


def _add_history(entry: dict):
    try:
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines() if HISTORY_FILE.exists() else []
        lines = (lines + [json.dumps(entry)])[-HISTORY_KEEP:]
        HISTORY_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def ask(system: str, user: str, model: str | None = None, kind: str = "", options: dict | None = None,
        images: list[str] | None = None, careful: bool = False, quick: bool = False) -> dict | None:
    """Ask the model; the answer streams in (shown live on the dashboard) and is parsed as JSON at the end.
    careful: think longer first; if that does not end in an answer, ask again with light thinking.
    quick: answer without thinking."""
    global busy
    model = model or MODEL  # the dashboard's choice, set at start (--model)
    t = time.time()
    last["gave_up"] = False
    try:
        if careful and model in THINK:
            if tell:
                tell(f"  thinking longer: {kind}")
            ans, thinking = _ask(system, user, model, kind + ", thinking longer", options, images, CAREFUL_THINK,
                                 CAREFUL_TOKENS, CAREFUL_TIMEOUT)
            if ans is not None or not thinking:  # not thinking: Ollama is down or stuck, so do not wait for it twice
                return ans
            last["gave_up"] = True
            if tell:
                tell(f"  no answer after {time.time() - t:.0f} s: asking again with light thinking")
        review = options and options.get("num_predict", 0) > OPTIONS["num_predict"]
        if quick:
            return _ask(system, user, model, kind, {**(options or OPTIONS), **QUICK}, images, False, 0, TIMEOUT)[0]
        room, limit = (REVIEW_THINK, REVIEW_TIMEOUT) if review else (THINK_TOKENS, TIMEOUT)
        ans, began = _ask(system, user, model, kind, options, images, THINK.get(model), room, limit)
        if ans is None and review and began and not last["raw"].strip() and last["error"].startswith("not JSON"):
            # All the room went into thinking (five questions in three reviews, 2026-12-29 and 30): once more, straight to the answer.
            if tell:
                tell(f"  {kind}: only thoughts came ({last['wrote']} tokens, {last['stop'] or 'no reason given'}); asking again without thinking")
            ans = _ask(system, user, model, kind + ", without thinking", {**options, **QUICK}, images, False, 0, limit)[0]
        return ans
    finally:
        last["seconds"] = time.time() - t  # both tries
        busy += last["seconds"]
        if tell and last["seconds"] > SLOW:  # a second question may follow: a sign of life in between
            tell(f"  Qwen4 took {last['seconds']:.0f} s" + (" and gave no answer" if last["error"] else ""))


def _ask(system: str, user: str, model: str, kind: str, options: dict | None, images: list[str] | None,
         think: str | None, think_tokens: int, limit: float) -> tuple[dict | None, bool]:
    """One call: (the answer or None, whether the model had begun to think or answer)."""
    began = False
    opts = dict(options or OPTIONS)
    if think:
        opts["num_predict"] = opts.get("num_predict", OPTIONS["num_predict"]) + think_tokens
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user, **({"images": images} if images else {})}],
        "format": "json",
        "stream": True,
        "keep_alive": "30m",  # stay loaded between decisions
        **({} if think is None else {"think": think}),  # False: no thinking; left out: the model's own level
        "options": opts,
    }).encode()
    req = urllib.request.Request(OLLAMA, data=body, headers={"Content-Type": "application/json"})
    t = time.time()
    entry = {"kind": kind, "started": time.strftime("%H:%M:%S"), "prompt": user, "text": "", "done": False,
             "seconds": 0.0, "error": ""}
    _write_live(entry)
    parts: list[str] = []
    shown = t
    last.update(tokens=0, think=think or "", stop="", wrote=0, first=0.0, load=0.0, asked=len(system) + len(user), thought=0)
    try:
        with urllib.request.urlopen(req, timeout=limit) as r:
            for raw in r:
                if not raw.strip():
                    continue
                chunk = json.loads(raw.decode())
                message = chunk.get("message", {})
                parts.append(message.get("content", ""))
                if message.get("thinking") or message.get("content"):
                    began = True
                    last["first"] = last["first"] or time.time() - t
                    last["thought"] += len(message.get("thinking") or "")
                    last["wrote"] += 1  # about one token a piece; the exact number comes at the end, if it gets there
                if time.time() - shown > LIVE_EVERY:
                    shown = time.time()
                    entry.update(text="".join(parts), seconds=round(shown - t, 1))
                    _write_live(entry)
                if chunk.get("done"):
                    last["tokens"] = chunk.get("prompt_eval_count") or 0
                    last["stop"] = chunk.get("done_reason") or ""  # "length": it ran out of room
                    last["wrote"] = chunk.get("eval_count") or last["wrote"]
                    last["load"] = (chunk.get("load_duration") or 0) / 1e9
                    break
                if time.time() - t > limit:
                    raise TimeoutError("took too long")
        text = "".join(parts)
        last.update(seconds=time.time() - t, error="", raw=text)
        return json.loads(text), began
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        last.update(seconds=time.time() - t, error=f"no answer: {e}", raw="")
    except ValueError as e:
        last.update(seconds=time.time() - t, error=f"not JSON: {e}", raw="".join(parts))
    finally:
        entry.update(text="".join(parts), done=True, seconds=round(time.time() - t, 1), error=last["error"])
        _write_live(entry)
        _add_history(entry)
    return None, began


def capabilities(model: str) -> set[str] | None:
    """What Ollama says the model can do ("completion", "vision", ...); None if it is not installed.
    Raises OSError if Ollama does not answer."""
    req = urllib.request.Request(OLLAMA_SHOW, data=json.dumps({"model": model}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return set(json.loads(r.read().decode()).get("capabilities") or [])
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


MODELS = {  # the dashboard's choices: only this computer's build of Qwen4
    MODEL: {
        # benchmarked 2026-12-21 on a Mac Studio (M5 Ultra, 96 GB) without the game running (tools/llmbench.py)
        MAC_MODEL: "Qwen4 35B-A3B with light thinking (2 to 3 s a decision, slowest 11 s, on an M5 Ultra without the "
                   "game running; right 11 and 12 of 15; needs Ollama 0.40.21 or newer)",
        PC_MODEL: "Qwen4 35B-A3B with light thinking (speed on this computer not measured; 37 GB, so part of it runs "
                  "from system RAM on most graphics cards)",
    }[MODEL],
}


def known_model(name: str | None) -> str:
    """The model to use for a saved choice: MODEL if the saved one is no longer offered."""
    return name if name in MODELS else MODEL


def problem() -> str:
    """Why the model cannot answer, and what to do about it; "" if it can."""
    try:
        if capabilities(MODEL) is None:
            return f"{MODEL} is not installed in Ollama, so the built-in rules play; run: ollama pull {MODEL}"
    except (OSError, ValueError):
        return "Ollama is not answering: the built-in rules play until it does (open the Ollama app)."
    return ""


GROWN = 1.2  # times its size on disk (Mac: 36 GB there, 24 GB when freshly loaded)
fresh = 0  # its size right after the last reload


def _unload() -> None:
    body = json.dumps({"model": MODEL, "keep_alive": 0}).encode()
    with urllib.request.urlopen(urllib.request.Request(OLLAMA.replace("/api/chat", "/api/generate"), data=body,
                                                       headers={"Content-Type": "application/json"}), timeout=10):
        pass


def unload() -> bool:
    """Take the model out of memory; False if Ollama does not answer."""
    try:
        _unload()
        return True
    except (OSError, ValueError):
        return False


def free_memory() -> str:
    """Unload the model once it holds much more memory than its own size, and load it again; what was done, or "".
    Ollama keeps pieces of old questions and never lets go of them on Apple Silicon: 24 GB became 55 GB in 40 minutes
    of play (2026-12-22, github.com/ollama/ollama/issues/17875)."""
    global fresh
    def size(what: str) -> int:
        with urllib.request.urlopen(OLLAMA.replace("/api/chat", what), timeout=3) as r:
            return next((m.get("size", 0) for m in json.loads(r.read())["models"] if m.get("name") == MODEL), 0)
    try:
        now, own = size("/api/ps"), size("/api/tags")
        if not own or now < max(own, fresh) * GROWN:  # fresh: never again and again if it is that big from the start
            return ""
        _unload()
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    warm_up()
    try:
        fresh = size("/api/ps")
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return f"{MODEL} had grown to {now / 1e9:.0f} GB (its own size: {own / 1e9:.0f} GB); loaded again"


def warm_up():
    """Load the model before the first real decision (the first call is slow)."""
    ask("Answer in JSON.", 'Reply with {"ok": true}.', kind="warm up")
