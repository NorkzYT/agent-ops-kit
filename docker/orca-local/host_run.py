"""One systemd socket invocation per command. Require Linux x86-64 and Landlock ABI 6."""
import ctypes as c
import errno
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile

WORKSPACE = Path("/opt/repos")
SCRATCH = Path(f"/var/tmp/orca-host-{os.getuid()}")
LIMIT = 8 * 1024 * 1024


def restrict():
    # systemd supplies seccomp. Refuse even a manually invoked copy without it.
    for family in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
        try:
            with socket.socket(family):
                raise RuntimeError("Missing network filter")
        except PermissionError as exc:
            if exc.errno != errno.EPERM:
                raise
    if os.uname().machine != "x86_64" or not os.getuid():
        raise RuntimeError("Unsupported host")
    SCRATCH.mkdir(mode=0o700, exist_ok=True)
    if SCRATCH.resolve(strict=True) != SCRATCH or SCRATCH.stat().st_uid != os.getuid() or SCRATCH.stat().st_mode & 0o077:
        raise RuntimeError("Invalid scratch directory")
    libc = c.CDLL(None, use_errno=True)

    def syscall(number, *args):
        value = libc.syscall(number, *args)
        if value < 0:
            raise OSError(c.get_errno(), "Landlock unavailable")
        return value

    # linux/landlock.h: handle filesystem rights through IOCTL_DEV, both TCP
    # rights, and isolate signals and abstract sockets from other domains.
    if syscall(444, None, 0, 1) < 6:
        raise RuntimeError("Landlock ABI 6 required")
    attr = c.create_string_buffer(struct.pack("=QQQ", 0xffff, 3, 3))
    rules = syscall(444, attr, 24, 0)
    def allow(path, access):
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            rule = c.create_string_buffer(struct.pack("=Qi", access, fd))
            syscall(445, rules, 1, rule, 0)
        finally:
            os.close(fd)

    execute, write, read, listing = 1, 2, 4, 8
    allow("/usr", execute | read | listing)
    for path in ("/etc/passwd", "/etc/group", "/etc/ld.so.cache", "/etc/os-release",
                 "/etc/localtime", "/dev/urandom", "/dev/random"):
        if os.path.exists(path):
            allow(path, read)
    for path in ("/dev/null", "/dev/zero"):
        allow(path, read | write)
    # Ordinary files, directories, pipes, symlinks and cross-directory renames.
    # Exclude device creation, socket creation and device ioctls.
    writable = 0x7fff & ~((1 << 6) | (1 << 9) | (1 << 11))
    allow(WORKSPACE, writable)
    allow(SCRATCH, writable)
    syscall(446, rules, 0)
    os.close(rules)


def serve():
    restrict()
    line = sys.stdin.buffer.readline(LIMIT + 1)
    if len(line) > LIMIT or not line.endswith(b"\n"):
        return
    command, data = json.loads(line)
    if not isinstance(command, str) or not isinstance(data, str):
        return
    env = dict(HOME=str(SCRATCH), TMPDIR=str(SCRATCH), LANG="C.UTF-8",
               PATH="/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin", GIT_TERMINAL_PROMPT="0")
    with tempfile.TemporaryFile(dir=SCRATCH) as source:
        source.write(data.encode())
        source.seek(0)
        proc = subprocess.Popen(["/bin/bash", "--noprofile", "--norc", "-c", command],
                                cwd=WORKSPACE, env=env, stdin=source, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, close_fds=True)
        # A cancelled Hermes command closes the socket. Service exit removes
        # the entire command cgroup, including descendants still holding pipes.
        while True:
            ready, _, _ = select.select([0, proc.stdout], [], [])
            if 0 in ready:
                return
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            sys.stdout.buffer.write(struct.pack("!i", len(chunk)) + chunk)
            sys.stdout.buffer.flush()
        while proc.poll() is None:
            if select.select([0], [], [], 0.1)[0]:
                return
        status = proc.returncode
        sys.stdout.buffer.write(struct.pack("!i", -status if status >= 0 else status - 128))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve()
