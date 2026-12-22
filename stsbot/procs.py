"""Find and stop running bots where there is no PowerShell (macOS), with psutil."""

from __future__ import annotations

import psutil


def is_bot(cmdline: list[str] | None, playing: bool = False) -> bool:
    """Was this command line started as "-m stsbot" (with --play, if `playing`)? A folder or another
    module with stsbot in its name does not count."""
    args = cmdline or []
    return any(a == "-m" and b == "stsbot" for a, b in zip(args, args[1:])) and (not playing or "--play" in args)


def bots(playing: bool = False) -> list[psutil.Process]:
    return [p for p in psutil.process_iter(["cmdline"]) if is_bot(p.info["cmdline"], playing)]


def stop_bots(playing: bool = False) -> int:
    """Stop them (by force after 3 seconds) and return how many there were."""
    found = bots(playing)
    for p in found:
        try:
            p.terminate()
        except psutil.NoSuchProcess:
            pass
    for p in psutil.wait_procs(found, timeout=3)[1]:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    return len(found)
