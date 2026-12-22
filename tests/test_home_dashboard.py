"""The dashboard on the Wi-Fi (tools/home_dashboard.py): who may do what, the idle time, and that stopping the
dashboard leaves the bot playing (run: python -m tests.test_home_dashboard). Never touches a real bot: requests
go to a stand-in dashboard, and the "bot" is a sleep command."""

import http.client
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer

from tools import home_dashboard as home

if sys.platform == "win32":
    print("test_home_dashboard: Mac only, skipped")
    sys.exit(0)

passed = failed = 0


def check(what, got, want):
    global passed, failed
    if got == want:
        passed += 1
    else:
        failed += 1
        print(f"FAIL {what}: got {got!r}, want {want!r}")


# ---------- addresses
check("the home network's names", [home.host_ok(h) for h in ("home.local:8766", "192.168.1.10:8766", "localhost", "[::1]:1")],
      [True] * 4)
check("other names", [home.host_ok(h) for h in ("evil.com", "home.local.evil.com", "", None, "[bad")], [False] * 5)
check("the Mac by its own address, loopback, a phone",
      [home.is_this_mac(c, "192.168.1.10") for c in ("192.168.1.10", "127.0.0.1", "192.168.1.50")], [True, True, False])

# ---------- requests, with a stand-in for the dashboard
seen, busy = [], {"busy": ""}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def address_string(self):
        return "unix"

    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        seen.append((self.command, self.path, body))
        out = json.dumps(busy | {"pad": "x" * 2000}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_POST = do_GET


class FakeServer(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True


tmp = tempfile.mkdtemp(dir="/tmp")
upstream = FakeServer(tmp + "/s", Fake)
server = home.Server(("127.0.0.1", 0), tmp + "/s")
for s in (upstream, server):
    threading.Thread(target=s.serve_forever, daemon=True).start()
port = server.server_address[1]


def call(method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body, {"Host": f"home.local:{port}", **(headers or {})})
    r = c.getresponse()
    return r.status, r.read(), r.headers


check("the Mac may control", json.loads(call("GET", "/api/access")[1]), {"control": True, "home": True})
check("the Mac's Start is passed on", (call("POST", "/api/start", body="{}")[0], seen[-1]), (200, ("POST", "/api/start", b"{}")))
real, home.is_this_mac = home.is_this_mac, lambda c, s: False  # from here on: a phone
check("a phone may look", json.loads(call("GET", "/api/access")[1])["control"], False)
check("a phone reads the status", call("GET", "/api/status")[0], 200)
n = len(seen)
check("a phone may not start, stop, save or draw",
      [call("POST", p, body="{}")[0] for p in ("/api/start", "/api/stop", "/api/settings", "/api/draw")], [403] * 4)
check("a phone may not open the pictures, however it is written",
      [call("GET", p)[0] for p in ("/api/images", "/images/a.jpg", "/%69mages/a.jpg", "//images/a.jpg")], [403] * 4)
check("none of that reached the dashboard", len(seen), n)
server.wifi_control = True
check("--wifi-control: a phone may", call("POST", "/api/stop", body="{}")[0], 200)
n = len(seen)
check("a POST from another website", call("POST", "/api/stop", {"Origin": "http://evil.com"}, "{}")[0], 403)
check("a page under another name", call("GET", "/", {"Host": "evil.com"})[0], 403)
check("neither reached the dashboard", len(seen), n)
check("a POST from this page", call("POST", "/api/stop", {"Origin": f"http://home.local:{port}"}, "{}")[0], 200)
check("long answers are packed", call("GET", "/api/status", {"Accept-Encoding": "gzip"})[2]["Content-Encoding"], "gzip")
home.is_this_mac = real

# ---------- idle time
server.last_used = time.time() - 700
check("idle time", json.loads(call("GET", "/api/activity")[1])["idle_seconds"] >= 700, True)
check("asking for it is not use", json.loads(call("GET", "/api/activity")[1])["idle_seconds"] >= 700, True)
call("GET", "/api/status")
check("reading the page is use", json.loads(call("GET", "/api/activity")[1])["idle_seconds"] < 5, True)
server.last_used, busy["busy"] = time.time() - 700, "drawing"
check("a drawing in progress is use", json.loads(call("GET", "/api/activity")[1])["idle_seconds"], 0)

# ---------- stopping the dashboard the way the Home Launcher does (its whole process group) leaves the bot running
stub = Path(tmp) / "python"  # becomes a plain sleep at once, so nothing takes it for a real bot
stub.write_text(f"#!/bin/sh\necho $$ > {tmp}/pid\nexec sleep 60\n")
stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
code = f"""
import sys, time
from pathlib import Path
from stsbot import dashboard
dashboard.bot_running = lambda: False
dashboard.LOGS = Path({tmp!r})
sys.executable = {str(stub)!r}
dashboard.start_bot()
time.sleep(60)
"""
dash = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
for _ in range(100):
    if (Path(tmp) / "pid").exists() and (Path(tmp) / "pid").read_text().strip():
        break
    time.sleep(0.1)
bot = int((Path(tmp) / "pid").read_text())
os.killpg(dash.pid, signal.SIGTERM)
dash.wait(timeout=10)
time.sleep(0.5)
try:
    os.kill(bot, 0)
    alive = True
    os.kill(bot, signal.SIGTERM)
except ProcessLookupError:
    alive = False
check("the bot plays on after the dashboard is stopped", alive, True)

print(f"test_home_dashboard: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
