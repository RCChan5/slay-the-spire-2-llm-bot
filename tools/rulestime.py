"""How the number of learned rules changes the time of a fight decision (python -m tools.rulestime [10 15 20 40]).

Takes the latest fight questions the bot really asked (data/llm_history.jsonl), puts each number of rules in them and
asks the model again. Nothing is clicked, and the dashboard's history is left alone. Stop the bot first: it shares the
model, so both would be slower. Rules come from context/; lessons from what_i_learned.md fill the bigger numbers.
"""

import json
import re
import statistics
import sys

from stsbot import brain, llm, review

PROMPTS = 4
REPEATS = 3
RULES = re.compile(r"(Rules learned from past runs \(follow them\):\n)(?:- .*\n?)+")


def pool() -> list[str]:
    out = [r for f in sorted(review.RULES_DIR.glob("*.md")) for r in f.read_text(encoding="utf-8").splitlines()]
    for f in (review.OLD_RULES_FILE, review.LESSONS_FILE):
        out += f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    return list(dict.fromkeys(l for l in out if l.startswith("- ")))


def fight_prompts() -> list[str]:
    found = {}  # one per turn, so that they differ
    for line in llm.HISTORY_FILE.read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e["kind"].startswith("fight") and RULES.search(e["prompt"]):
            found[e["kind"].split(",")[1]] = e["prompt"]
    return list(found.values())[-PROMPTS:]


def main():
    sizes = [int(a) for a in sys.argv[1:]] or [10, 15, 20, 40]
    prompts, rules = fight_prompts(), pool()
    if not prompts or len(rules) < max(sizes):
        sys.exit(f"{len(prompts)} fight questions and {len(rules)} different rules found: not enough to time {max(sizes)} rules")
    llm._write_live = llm._add_history = lambda entry: None
    llm.warm_up()
    seconds, tokens, failed = ({n: [] for n in sizes} for _ in range(3))
    for k in range(REPEATS):
        for n in sizes[k % len(sizes):] + sizes[:k % len(sizes)]:
            for p in prompts:
                block = "\n".join(rules[:n]) + "\n"
                ans = llm.ask(brain.FIGHT_SYSTEM, RULES.sub(lambda m: m.group(1) + block, p), kind="fight, timing")
                seconds[n].append(llm.last["seconds"])
                if ans is None:
                    failed[n].append(llm.last["error"])
                else:
                    tokens[n].append(llm.last["prompt_tokens"])
    for n in sizes:
        print(f"{n} rules: median {statistics.median(seconds[n]):.1f} s, mean {statistics.mean(seconds[n]):.1f} s, slowest "
              f"{max(seconds[n]):.1f} s, {len(failed[n])} of {len(seconds[n])} without an answer, "
              f"question up to {max(tokens[n], default=0)} tokens of {llm.OPTIONS['num_ctx']} (the answer needs up to "
              f"{llm.OPTIONS['num_predict'] + llm.THINK_TOKENS})")


if __name__ == "__main__":
    main()
