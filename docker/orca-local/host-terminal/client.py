"""Stream host output to the Hermes process handle. Closing cancels the command."""
import socket
import struct
import sys


def run(packet, path="/state/host.sock"):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.connect(path)
        conn.sendall(packet + b"\n")
        with conn.makefile("rb") as stream:
            while True:
                size, = struct.unpack("!i", stream.read(4))
                if size <= 0:
                    return -size
                if size > 65536:
                    raise ValueError("Invalid frame")
                sys.stdout.buffer.write(stream.read(size))
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        sys.exit(run(sys.stdin.buffer.read()))
    except (OSError, ValueError, struct.error):
        sys.exit("Private host terminal unavailable or command interrupted")
