"""Ask macOS to run the bot like a program the user is working with.

What the Claude app starts, and what those programs start, runs in macOS's background band: only on the slower cores, and
after everything else. Reading the screen took about 2.4 s there and 1.7 s in a bot started from the dashboard. Each call here
is one that a program may make for itself, without special rights; other programs keep their priority. If the system
set the limit from outside, they change nothing and do no harm.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

PRIO_DARWIN_PROCESS = 4  # <sys/resource.h>; 0 takes a process out of the background band
USER_INITIATED = 0x19  # QOS_CLASS_USER_INITIATED, <sys/qos.h>
ACTIVITY = 0x00FFFFFF | 0xFF00000000  # NSActivityUserInitiated | NSActivityLatencyCritical: no App Nap
BACKGROUND = 4  # the scheduler priority of that band; ordinary programs have 20 to 47

_activity = None  # lasts as long as it is kept


def scheduler_priority() -> int | None:
    """This process's priority as `ps` shows it; None if not known."""
    try:
        out = subprocess.run(["ps", "-o", "pri=", "-p", str(os.getpid())], capture_output=True, text=True, timeout=5).stdout
        return int(out.split()[0])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def normal() -> str:
    """Leave the background band. Call it on the main thread, before the reading models start their threads.
    Returns a line for the log if the bot still runs in the background, else ""."""
    global _activity
    if sys.platform != "darwin":
        return ""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.setpriority(PRIO_DARWIN_PROCESS, 0, 0)
    libc.pthread_set_qos_class_self_np(USER_INITIATED, 0)
    try:
        from Foundation import NSProcessInfo
        _activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(ACTIVITY, "playing the game")
    except ImportError:
        pass
    now = scheduler_priority()
    if now is not None and now <= BACKGROUND:
        return "macOS runs the bot at background priority, so it reads the screen slowly; started from the dashboard it is faster"
    return ""
