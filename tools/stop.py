"""Stop every running stsbot (only processes started as "-m stsbot"; nothing else is touched).

    python -m tools.stop
"""

import subprocess
import sys

if sys.platform == "win32":
    ps = ("Get-CimInstance Win32_Process -Filter \"Name = 'python.exe'\" | "
          "Where-Object { $_.CommandLine -match '-m stsbot( |$)' } | "
          "ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout.split()
    n = len(out)
else:
    from stsbot.procs import stop_bots
    n = stop_bots()
print(f"stopped {n} stsbot process(es)" if n else "no stsbot running")
