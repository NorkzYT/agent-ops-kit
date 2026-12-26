"""A loopback-only Orca pane for one running Android emulator."""
import argparse
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = Path(__file__).with_name("index.html")
KEYS = {"back": "4", "home": "3", "recent": "187", "wake": "224"}


def command(action, width, height):
    if not isinstance(action, list) or not action:
        raise ValueError
    kind, *args = action
    if not args and kind in KEYS:
        return ["keyevent", KEYS[kind]]
    if kind not in ("tap", "swipe") or len(args) != (2 if kind == "tap" else 5):
        raise ValueError
    limits = (width, height, width, height, 2001)
    if any(type(v) is not int or not 0 <= v < limit for v, limit in zip(args, limits)):
        raise ValueError
    return [kind, *map(str, args)]


def select(adb, serial):
    if not re.fullmatch(r"emulator-[0-9]+", serial):
        raise ValueError("Specify a running Android emulator serial")
    devices = subprocess.check_output([adb, "devices", "-l"], text=True, timeout=8)
    match = re.search(rf"^{serial}\s+device\b.*\btransport_id:(\d+)\b", devices, re.M)
    if not match:
        raise ValueError("Emulator offline or absent")
    # Stop reaching the device when its current ADB connection ends.
    target = [adb, "-t", match[1]]
    size = subprocess.check_output([*target, "shell", "wm", "size"], text=True, timeout=8)
    w, h = re.findall(r"size: (\d+)x(\d+)", size)[-1]
    return target, int(w), int(h)


class Display:
    def __init__(self, adb, serial):
        self.target, self.width, self.height = select(adb, serial)
        self.serial = serial
        self.condition = threading.Condition()
        self.frame = None
        self.last = time.monotonic()
        self.last_viewer = self.last
        self.worker = None
        self.input_lock = threading.Lock()

    def check(self):
        actual = subprocess.check_output([*self.target, "get-serialno"], timeout=5, text=True)
        if actual.strip() != self.serial:
            raise ValueError

    def input(self, data):
        args = command(data, self.width, self.height)
        with self.input_lock:
            self.check()
            subprocess.run([*self.target, "shell", "input", *args], check=True, timeout=6,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def next(self):
        with self.condition:
            self.last = time.monotonic()
            # Android periodically ends screenrecord. Start its replacement
            # within the same request so the pane doesn't flash blank on renewal.
            for _ in range(2):
                if self.worker is None:
                    self.worker = threading.Thread(target=self.capture, daemon=True)
                    self.worker.start()
                old = self.frame
                self.condition.wait_for(lambda: self.frame is not old or self.worker is None, timeout=3)
                if self.frame is not None or old is None:
                    return self.frame

    def capture(self):
        # ADB streams video over a pipe. No recording or screenshot files.
        scale = min(1, 1200 / max(self.width, self.height))
        size = "x".join(str(int(n * scale / 2) * 2) for n in (self.width, self.height))
        try:
            self.check()
            with subprocess.Popen([*self.target, "exec-out", "screenrecord", "--output-format=h264",
                                   "--size", size, "--bit-rate", "2M", "--time-limit", "60", "-"],
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as src:
                try:
                    with subprocess.Popen(["ffmpeg", "-loglevel", "error", "-probesize", "32",
                                           "-analyzeduration", "0", "-flags", "low_delay", "-f", "h264",
                                           "-i", "pipe:0", "-f", "image2pipe", "-c:v", "mjpeg",
                                           "-threads", "2", "-q:v", "5", "pipe:1"],
                                          stdin=src.stdout, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL) as decoder:
                        try:
                            buf = b""
                            while time.monotonic() - self.last < 8:
                                block = decoder.stdout.read1(65536)
                                if not block:
                                    break
                                buf += block
                                if len(buf) > 5_000_000:
                                    break
                                while (end := buf.find(b"\xff\xd9")) >= 0:
                                    with self.condition:
                                        self.frame, buf = buf[:end+2], buf[end+2:]
                                        self.condition.notify_all()
                        finally:
                            decoder.kill()
                finally:
                    src.kill()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        finally:
            with self.condition:
                self.worker = None
                self.frame = None
                self.condition.notify_all()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, code, data=b"", mime="text/plain"):
        self.send_response(code)
        if mime == "image/jpeg":
            self.send_header("X-Width", str(self.server.display.width))
            self.send_header("X-Height", str(self.server.display.height))
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; img-src blob:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host") != self.server.host:
            return self.respond(404)
        self.respond(200, PAGE.read_bytes(), "text/html; charset=utf-8")

    def do_POST(self):
        if (self.headers.get("Host") != self.server.host
                or self.headers.get("Origin") != "http://" + self.server.host
                or not hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                                           self.server.auth)):
            return self.respond(403)
        display = self.server.display
        # A background tab can renew its session without keeping screenrecord
        # running. Capture still stops eight seconds after the last frame poll.
        if self.path in ("/frame", "/keepalive"):
            display.last_viewer = time.monotonic()
        if self.path == "/keepalive":
            return self.respond(204)
        if self.path == "/frame":
            frame = display.next()
            return self.respond(200, frame, "image/jpeg") if frame else self.respond(503)
        if self.path != "/input":
            return self.respond(404)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 128:
                raise ValueError
            display.input(json.loads(self.rfile.read(size)))
        except (ValueError, TypeError, OSError, subprocess.SubprocessError):
            return self.respond(400)
        self.respond(204)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial")
    args = parser.parse_args()
    adb = shutil.which("adb") or str(Path(os.environ.get("ANDROID_HOME", Path.home() / "Android/Sdk"))
                                     / "platform-tools/adb")
    if not shutil.which("ffmpeg"):
        raise SystemExit("Install ffmpeg first")
    display = Display(adb, args.serial)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.host = "127.0.0.1:" + str(server.server_port)
        server.display = display
        token = secrets.token_urlsafe()
        server.auth = ("Bearer " + token).encode()
        print(f"http://{server.host}/#{token}", flush=True)
        server.timeout = 3
        while time.monotonic() - display.last_viewer < 900:
            server.handle_request()


if __name__ == "__main__":
    main()
