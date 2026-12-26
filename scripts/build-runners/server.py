"""TLS listener bound to the coordinator's Tailscale IPv4 address."""

import hashlib
import hmac
import ipaddress
import json
import os
import re
import ssl
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "hermes/skills/kanban-workflow/scripts"))
import build_queue as queue


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # no headers, tokens, source paths or build output in the journal

    def reply(self, data):
        if not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/setup" and self.server.pairing_until > time.time():
            return self.reply((HERE / "build_runner.py").read_bytes())
        self.send_error(404)

    def do_POST(self):
        try:
            lane = self.server.peers[self.client_address[0]]
            key = queue.ROOT / (lane + ".key")
            token = self.headers.get("Authorization", "")
            if not re.fullmatch("Bearer [0-9a-f]{64}", token):
                raise ValueError
            hashed = hashlib.sha256(token.encode()).hexdigest()
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 65536:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if self.path == "/pair" and data["lane"] == lane and not key.exists():
                if time.time() >= self.server.pairing_until:
                    raise ValueError
                with key.open("x") as f:
                    f.write(hashed)
            if not key.exists() or not hmac.compare_digest(key.read_text(), hashed):
                raise ValueError
            if self.path == "/pair":
                return self.reply({})
            if self.path == "/claim":
                (queue.ROOT / (lane + ".seen")).touch()
            try:
                self.reply(queue.handle(lane, self.path[1:], data))
            except (ValueError, KeyError, TypeError, AttributeError):
                self.send_error(409)
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            self.send_error(403)


class Server(HTTPServer):
    def verify_request(self, request, client_address):
        return client_address[0] in self.peers

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        if addr[0] not in self.peers:
            sock.close()
            raise ConnectionRefusedError
        return self.ctx.wrap_socket(sock, server_side=True), addr


def serve():
    os.umask(0o077)
    config = json.loads((queue.ROOT / "server.json").read_text())
    for address in [config["bind"], *config["peers"]]:
        if ipaddress.ip_address(address) not in ipaddress.ip_network("100.64.0.0/10"):
            raise ValueError("Private tailnet IPv4 required")
    with Server((config["bind"], 9447), Handler) as server:
        server.peers = config["peers"]
        server.pairing_until = config["pairing_until"]
        server.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.ctx.load_cert_chain(queue.ROOT / "cert.pem", queue.ROOT / "key.pem")
        server.serve_forever()


if __name__ == "__main__":
    serve()
