"""Hermes terminal environment for the opt-in offline host runner."""
import json
import os
from pathlib import Path
import shlex
import sys

from agent.runtime_cwd import scoped_session_cwd
from agent.terminal_env_provider import TerminalEnvironmentProvider
from terminal_backends.environment import BaseEnvironment
from terminal_backends.environment_output import _popen_bash


class HostEnvironment(BaseEnvironment):
    def get_temp_dir(self):
        return f"/var/tmp/orca-host-{os.getuid()}"

    def _run_bash(self, cmd_string, *, login=False, timeout=120, stdin_data=None):
        packet = json.dumps([cmd_string, stdin_data or ""])
        return _popen_bash([sys.executable, "-I", "-B", str(Path(__file__).with_name("client.py"))], packet)

    def cleanup(self):
        paths = shlex.join([self._snapshot_path, self._cwd_file])
        proc = self._run_bash("rm -f -- " + paths)
        try:
            proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


class HostProvider(TerminalEnvironmentProvider):
    name = "workstation"
    is_remote = True
    is_container = False
    skip_container_guards = False
    env_description = "the offline Linux workstation under /opt/repos"

    @property
    def default_cwd(self):
        # ACP sets a logical session directory. Hermes only maps it into
        # TERMINAL_CWD automatically for its local and mounted Docker backends.
        selected = scoped_session_cwd()
        path = Path(selected or "/opt/repos")
        return str(path) if path.is_relative_to("/opt/repos") and ".." not in path.parts else "/opt/repos"

    def is_available(self):
        return Path("/state/host.sock").is_socket()

    def create_environment(self, *, cwd, timeout, **kwargs):
        if not self.is_available():
            raise RuntimeError("Private host terminal unavailable")
        path = Path(self.default_cwd if not cwd or cwd == "/opt/repos" else cwd)
        if not path.is_relative_to("/opt/repos") or ".." in path.parts:
            path = Path(self.default_cwd)
        environment = HostEnvironment(str(path), timeout)
        environment.init_session()
        return environment


def register(ctx):
    ctx.register_terminal_environment_provider(HostProvider())
