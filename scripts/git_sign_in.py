"""The environment of a run that must not reach the owner's GitHub sign-in by accident. See docs/orca-fleet.md.

This stops mistakes. It does not stop a program that removes these settings again or reads the sign-in's files itself.
A process that is approved to push does not use this and keeps its sign-in, but never hands it to an agent.
"""
import os
from pathlib import Path
import sys

HELPERS = ("credential.helper", "credential.https://github.com.helper", "credential.https://gist.github.com.helper")
TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


def empty_folder():
    """A folder for the settings of gh that nobody can write to. One that holds anything ends the start."""
    folder = Path.home() / ".local/share/agent-ops-kit/no-github-sign-in"
    if not folder.is_dir() and not folder.is_symlink():
        folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink() or any(folder.iterdir()):
        raise ValueError(f"This folder must be empty, or agents could find a GitHub sign-in in it: {folder}")
    if folder.stat().st_mode & 0o777 != 0o500:  # a service may have a home that it cannot write to
        folder.chmod(0o500)
    return folder


def without_sign_in(env=None, folder=None):
    """A copy of the environment in which git and gh find no sign-in. The folder is for a sandbox with an empty one."""
    env = dict(os.environ if env is None else env)
    count = env.get("GIT_CONFIG_COUNT") or "0"
    if not (count.isascii() and count.isdigit()):
        raise ValueError("GIT_CONFIG_COUNT is not a number")
    # An empty value clears the list of helpers that Git has read so far. So these come after all that are there.
    for number, key in enumerate(HELPERS, int(count)):
        env.update({f"GIT_CONFIG_KEY_{number}": key, f"GIT_CONFIG_VALUE_{number}": ""})
    env["GIT_CONFIG_COUNT"] = str(int(count) + len(HELPERS))
    if env.get("GIT_CONFIG_PARAMETERS"):  # the settings of a `git -c` around this run, which Git reads last
        env["GIT_CONFIG_PARAMETERS"] += " 'credential.helper='"
    for name in (*TOKENS, "SSH_ASKPASS"):
        env.pop(name, None)
    # GIT_ASKPASS is empty and not removed, because Git would then ask the program in core.askPass. gh asks the keyring
    # of the desktop even with an empty folder, and without the address of the bus it would look for the bus itself.
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GH_CONFIG_DIR=str(folder or empty_folder()),
               DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null")
    return env


if __name__ == "__main__":  # an install makes the folder, before a service needs it
    try:
        empty_folder()
    except (OSError, ValueError) as error:
        sys.exit(f"git-sign-in: {error}")
