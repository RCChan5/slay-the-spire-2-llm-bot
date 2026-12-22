"""The dashboard for the home.local page: open to the Wi-Fi, on its own port (8766), stopped again when idle.

    /usr/bin/python3 tools/home_dashboard.py [--wifi-control] [--port 8766]

The Home Launcher (one entry in its tools.json) runs this. It starts the normal dashboard
(stsbot/dashboard.py) on a private socket that only this program can reach, and passes requests on to it:

- Other devices may look, not touch: Start, Stop, settings, drawing and the images folder work only from the Mac itself.
  --wifi-control lets every device on the Wi-Fi use them (there is no PIN).
- /api/activity tells the launcher how long nobody has used the page. A drawing in progress counts as use.
- Stopping this program stops the dashboard only. The bot runs in a session of its own and plays on.

It runs on the Mac's built-in Python (3.9, standard library only) because the Mac's firewall already lets that
one accept connections; the bot's own Python would need a new firewall permission.
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import ipaddress
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
PORT = 8766  # 8765 is the dashboard that tools.start opens on this Mac only
MAX_BODY = 64 * 1024
LOOK = ("/", "/api/status", "/api/llm", "/api/lessons")  # what a device that may only look can open
PASS_ON = ("Content-Type", "Cache-Control", "ETag", "Last-Modified")


def host_ok(host: str | None) -> bool:
    """Is this address one of the home network's own? Another site's name pointed at this Mac is refused."""
    try:
        name = (urlsplit("//" + (host or "")).hostname or "").rstrip(".")
    except ValueError:
        return False
    if name == "localhost" or name.endswith(".local"):
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def origin_ok(origin: str | None, host: str | None) -> bool:
    """A browser names the page that sends a POST: only this dashboard's own page may."""
    return origin is None or urlsplit(origin).netloc == (host or "")


def is_this_mac(client: str, server: str) -> bool:
    """The Mac opening its own page, also by its Wi-Fi address (home.local): both ends are then the same address."""
    return client == server or ipaddress.ip_address(client).is_loopback


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 30):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, upstream: str, wifi_control: bool = False):
        super().__init__(address, Handler)
        self.upstream = upstream
        self.wifi_control = wifi_control
        self.last_used = time.time()

    def ask(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None, timeout: float = 30):
        c = UnixConnection(self.upstream, timeout)
        try:
            c.request(method, path, body, headers or {})
            r = c.getresponse()
            return r.status, r.headers, r.read()
        finally:
            c.close()

    def idle_seconds(self) -> int:
        if json.loads(self.ask("GET", "/api/status", timeout=10)[2]).get("busy"):
            self.last_used = time.time()  # stopping halfway through a drawing would leave the bot stopped
        return round(time.time() - self.last_used)


class Handler(BaseHTTPRequestHandler):
    server_version = "StsBotHome/1.0"

    def log_message(self, *a):
        pass

    def reply(self, code: int, body, headers: dict | None = None):
        if not isinstance(body, bytes):
            body, headers = json.dumps(body).encode(), {"Content-Type": "application/json"}
        headers = dict(headers or {})
        text = headers.get("Content-Type", "").startswith(("text/", "application/json"))
        if text and len(body) > 1000 and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 3)  # the bot's prompts are long and much alike
            headers["Content-Encoding"] = "gzip"
        headers.setdefault("Cache-Control", "no-cache")
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def may_control(self) -> bool:
        return self.server.wifi_control or is_this_mac(self.client_address[0], self.connection.getsockname()[0])

    def handle_request(self):
        try:
            self.answer()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the phone went away

    def answer(self):
        host = self.headers.get("Host")
        if not host_ok(host):
            return self.reply(403, {"detail": "open this page through home.local"})
        path = self.path.split("?")[0]
        body = None
        try:
            if self.command == "GET" and path == "/api/activity":
                return self.reply(200, {"idle_seconds": self.server.idle_seconds()})
            self.server.last_used = time.time()
            if self.command == "GET" and path == "/api/access":
                return self.reply(200, {"control": self.may_control(), "home": True})
            if self.command == "POST":
                if not origin_ok(self.headers.get("Origin"), host):
                    return self.reply(403, {"detail": "that came from another page"})
                if not self.may_control():
                    return self.reply(403, {"detail": "view only: use the Mac itself to control the bot"})
                length = self.headers.get("Content-Length", "0")
                if not length.isdigit() or int(length) > MAX_BODY:
                    return self.reply(400, {"detail": "bad request"})
                body = self.rfile.read(int(length))
            elif path not in LOOK and not self.may_control():
                return self.reply(403, {"detail": "view only"})
            sent = {"Content-Type": self.headers["Content-Type"]} if self.headers.get("Content-Type") else {}
            code, got, data = self.server.ask(self.command, self.path, body, sent)
        except (OSError, http.client.HTTPException, ValueError):
            return self.reply(502, {"detail": "the dashboard is not answering"})
        self.reply(code, data, {k: got[k] for k in PASS_ON if got.get(k)})

    do_GET = do_POST = handle_request


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--wifi-control", action="store_true", help="other devices may start, stop and draw too")
    a = ap.parse_args()

    folder = tempfile.mkdtemp(prefix="stsbot-", dir="/tmp")  # only this user can open it; a socket's path must be short
    upstream = os.path.join(folder, "s")
    server = Server(("0.0.0.0", a.port), upstream, a.wifi_control)
    python = os.environ.get("STSBOT_PYTHON") or str(ROOT / ".venv" / "bin" / "python")
    child = subprocess.Popen([python, "-m", "stsbot.dashboard", "--uds", upstream], cwd=str(ROOT))

    def stop(*_):
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"STS2 Bot dashboard on port {a.port}, "
          f"{'every device can control the bot' if a.wifi_control else 'other devices can only look'}", flush=True)
    try:
        code = child.wait()
        print(f"the dashboard ended by itself ({code})", flush=True)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
        shutil.rmtree(folder, ignore_errors=True)
        print("stopped", flush=True)


if __name__ == "__main__":
    main()
