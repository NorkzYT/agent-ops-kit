"""Single upstream for the separate hosted agent. Never log requests or forward credentials."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re

HOST = "api.refuseless.com"
PATH = "/v1/chat/completions"


def credential(path):
    rows = [line.strip() for line in path.read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    if len(rows) != 1 or not rows[0].startswith("REFUSELESS_API_KEY="):
        raise ValueError("Expected a single REFUSELESS_API_KEY assignment")
    key = rows[0].split("=", 1)[1].strip().strip("\"'")
    if not re.fullmatch(r"[!-~]{12,512}", key):
        raise ValueError("Invalid credential format")
    return key


def payload(path, data, models, effort):
    if path != PATH or data.get("model") not in models or not isinstance(data.get("messages"), list):
        raise ValueError()
    data["reasoning_effort"] = effort
    return json.dumps(data).encode()


class Bridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16 * 1024 ** 2:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            body = payload(self.path, data, self.server.models, self.server.effort)
        except (ValueError, TypeError, AttributeError):
            self.send_error(400, "Hosted request refused")
            return
        conn = http.client.HTTPSConnection(HOST, timeout=600)
        try:
            conn.request("POST", PATH, body, {"Content-Type": "application/json",
                                             "Authorization": "Bearer " + self.server.key})
            response = conn.getresponse()
            if response.status != 200:
                self.send_error(response.status if 400 <= response.status < 600 else 502,
                                "Hosted provider refused request")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if data.get("stream") else "application/json")
            self.end_headers()
            while chunk := response.read1(65536):
                self.wfile.write(chunk)
        finally:
            conn.close()


if __name__ == "__main__":
    with ThreadingHTTPServer(("", 8080), Bridge) as server:
        server.models = json.loads(os.environ["HOSTED_MODELS"])
        server.effort = os.environ["HOSTED_EFFORT"]
        server.key = credential(Path("/run/secrets/provider"))
        server.serve_forever()
