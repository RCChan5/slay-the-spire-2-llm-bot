"""Run every test script at once and show only what matters: python -m tests.all [name ...]

Each tests/test_*.py is a script of its own, run in its own process, a few at a time. A script that fails prints its last
lines. test_fights and test_screen read pictures from shots/ with the real text reader, which takes much memory, so
they run only when named: python -m tests.all fights
"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
BY_NAME_ONLY = {"fights", "screen"}


def run(name: str) -> tuple[str, int, str]:
    try:
        p = subprocess.run([sys.executable, "-m", f"tests.test_{name}"], cwd=HERE.parent, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=300, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return name, p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return name, 1, "no end after 300 s"


def main() -> int:
    every = sorted(f.stem.removeprefix("test_") for f in HERE.glob("test_*.py"))
    names = [n.removeprefix("test_") for n in sys.argv[1:]] or [n for n in every if n not in BY_NAME_ONLY]
    if unknown := [n for n in names if n not in every]:
        print("no such test:", ", ".join(unknown))
        return 2
    with ThreadPoolExecutor(1 if BY_NAME_ONLY & set(names) else min(4, os.cpu_count() or 1)) as pool:
        results = list(pool.map(run, names))
    failed = [r for r in results if r[1]]
    for name, _, out in failed:
        print(f"--- test_{name}", *out.splitlines()[-15:], sep="\n")
    print(f"{len(results) - len(failed)} of {len(results)} test scripts passed"
          + (f"; failed: {', '.join(r[0] for r in failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
