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
failed = 0
for what, got, want in (
    ("cards that follow a plan do not count", [r["seconds"] for r in T.questions([f])], [5.0, 20.0, 12.0]),
    ("nothing after --until", [r["seconds"] for r in T.questions([f], "2026-12-23T13:50")], [5.0, 20.0]),
    ("a limit of 10 s: 10 and 2 s saved, one answer lost", T.limit_cost(T.questions([f]), 10), (12.0, 1)),
):
    if got != want:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")
print(f"test_thinkreport: {3 - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
