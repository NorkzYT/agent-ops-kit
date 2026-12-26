"""One remote shell command per request. Only the host has the pinned SSH destination."""
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import time

LIMIT = 16384
TIMEOUT = 300
UNCERTAIN = "SSH interrupted. Check remote effects before retrying."
CHECK = "Tailscale needs operator approval. Run tailscale ssh USER@IP true on the workstation first."


def destination(user, ip):
    if (not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user) or user == "root"
            or ipaddress.IPv4Address(ip) not in ipaddress.ip_network("100.64.0.0/10")):
        raise ValueError("Expected a non-root account and a Tailscale IPv4 address")
    return f"{user}@{ip}"


def remote(args, folder, cancel=0):
    if not isinstance(args, dict) or set(args) != {"command"}:
        raise ValueError()
    script = args["command"]
    if not isinstance(script, str) or not script.strip() or "\0" in script or len(script.encode()) > LIMIT:
        raise ValueError()
    peer = destination(**json.loads((folder / "peer.json").read_bytes()))
    # No host shell, user SSH configuration, agent, port forwarding or private keys.
    # Only a fixed command enters argv. The supplied script goes to the remote stdin.
    cmd = ["/usr/bin/ssh", "-4", "-B", "tailscale0", "-F", "/dev/null", "-T",
           "-oBatchMode=yes", "-oIdentityAgent=none", "-oPreferredAuthentications=none",
           "-oClearAllForwardings=yes", "-oConnectTimeout=10", "-oStrictHostKeyChecking=yes",
           "-oGlobalKnownHostsFile=/dev/null", "-oUserKnownHostsFile=" + str(folder / "known_hosts"),
           peer, "/bin/sh -s"]
    with subprocess.Popen(cmd, env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        try:
            child.stdin.write(script.encode() + b"\n")
            child.stdin.close()
            output = bytearray()
            deadline = time.monotonic() + TIMEOUT
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return dict(error=UNCERTAIN)
                ready = select.select([cancel, child.stdout], [], [], left)[0]
                if not ready or cancel in ready:
                    return dict(error=UNCERTAIN)
                chunk = os.read(child.stdout.fileno(), LIMIT + 1 - len(output))
                if not chunk:
                    break
                output.extend(chunk)
                if b"Tailscale SSH requires an additional check" in output or b"login.tailscale.com/" in output:
                    return dict(error=CHECK)
                if len(output) > LIMIT:
                    return dict(error="Output exceeded 16 KiB. " + UNCERTAIN)
            code = child.wait(timeout=max(0.1, deadline - time.monotonic()))
            result = dict(exit_code=code, output=output.decode(errors="replace"))
            if code == 255 or code < 0:
                result["error"] = UNCERTAIN
            return result
        finally:
            if child.poll() is None:
                child.kill()


def serve():
    try:
        line = sys.stdin.buffer.readline(2 * LIMIT + 1)
        if len(line) > 2 * LIMIT or not line.endswith(b"\n"):
            raise ValueError()
        result = remote(json.loads(line), Path(__file__).parent)
    except (ValueError, TypeError):
        result = dict(error="Expected only a nonempty command for the configured peer")
    except (OSError, subprocess.SubprocessError):
        result = dict(error=UNCERTAIN)
    print(json.dumps(result), flush=True)


def run(command: str) -> str:
    """Run a noninteractive shell command on the configured Raspberry Pi via Tailscale SSH.
    Use only for authorized remote tasks. Each call starts in the remote home. Limit 300s, 16 KiB.
    """
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(TIMEOUT + 15)
            conn.connect("/state/tail-ssh.sock")
            conn.sendall(json.dumps(dict(command=command), ensure_ascii=False).encode() + b"\n")
            with conn.makefile("rb") as stream:
                return json.dumps(json.loads(stream.readline(12 * LIMIT)))
    except (OSError, ValueError):
        return json.dumps(dict(error=UNCERTAIN))


if __name__ == "__main__":
    if sys.argv[1:] == ["--host"]:
        serve()
    else:
        sys.path.append("/deps")
        from mcp.server.mcpserver import MCPServer
        server = MCPServer("tail_ssh")
        server.tool()(run)
        server.run()
