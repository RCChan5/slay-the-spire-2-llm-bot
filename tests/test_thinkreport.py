"""The report on Qwen4's fight answers (run: python -m tests.test_thinkreport)."""

import json
import sys
import tempfile
from pathlib import Path

from tools import thinkreport as T

rows = [{"kind": "llm_fight", "source": s, "seconds": n, "t": t, "error": "no answer" if s == "simulator" else ""} for s, n, t in (
    ("llm", 5.0, "2026-12-23T10:00:00"), ("llm plan", 5.0, "2026-12-23T10:00:09"), ("simulator", 20.0, "2026-12-23T10:01:00"),
    ("llm", 12.0, "2026-12-23T14:00:00"))] + [{"kind": "timing"}]
f = Path(tempfile.mkdtemp()) / "a.jsonl"
f.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json \"llm_fight\"\n", encoding="utf-8")
old = [{"kind": "combat", "plan": "Bash -> enemy 1 , Strike -> enemy 2, end turn (deal 14)"},
       {"kind": "llm_fight", "source": "llm", "choice": "Bash -> enemy 1", "seconds": 3.0},
       {"kind": "llm_fight", "source": "llm plan", "choice": "Strike -> enemy 2"},
       {"kind": "combat", "plan": "Defend, end turn (block 5)"}, {"kind": "lookahead", "plan": "Strike -> enemy 1, end turn (x)"},
       {"kind": "llm_fight", "source": "llm", "choice": "Defend", "seconds": 4.0},
       {"kind": "combat", "plan": "End turn (no plays)"},
       {"kind": "llm_fight", "source": "llm", "choice": "end turn", "seconds": 1.0},
       {"kind": "combat", "plan": "x"},
       {"kind": "llm_fight", "source": "llm", "choice": "Defend", "seconds": 2.0, "sim": "Strike, end turn (y)", "same": True, "lead": 4.0}]
g = f.with_name("b.jsonl")
g.write_text("\n".join(json.dumps(r) for r in old), encoding="utf-8")
h = f.with_name("c.jsonl")
h.write_text(json.dumps({"kind": "llm_potion", "source": "rules", "seconds": 1.0, "asks": [
    {"seconds": 34.0, "refused": "too expensive"}, {"seconds": 1.0, "refused": ""}]}), encoding="utf-8")
failed = 0
for what, got, want in (
    ("cards that follow a plan do not count", [r["seconds"] for r in T.questions([f])], [5.0, 20.0, 12.0]),
    ("nothing after --until", [r["seconds"] for r in T.questions([f], "2026-12-23T13:50")], [5.0, 20.0]),
    ("a limit of 10 s: 10 and 2 s saved, one answer lost", T.limit_cost(T.questions([f]), 10), (12.0, 1)),
    ("the simulator's first card, also after looking ahead", [r["first"] for r in T.agreement([g])], [True, False, True, False]),
    ("both of two questions count, also before a potion", [(r["source"], r["seconds"]) for r in T.questions([h])],
     [("asked again", 34.0), ("rules", 1.0)]),
    ("newer logs say more", [(r["same"], r["lead"]) for r in T.agreement([g])], [(None, None)] * 3 + [(True, 4.0)]),
):
    if got != want:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")
print(f"test_thinkreport: {6 - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
