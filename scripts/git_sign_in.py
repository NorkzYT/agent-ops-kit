"""The environment of a run that must not reach the owner's GitHub sign-in by accident. See docs/orca-fleet.md.

This stops mistakes. It does not stop a program that removes these settings again or reads the sign-in's files itself.
A process that is approved to push does not use this and keeps its sign-in, but never hands it to an agent.
"""
import os
from pathlib import Path
import re
import sys

HELPERS = ("credential.helper", "credential.https://github.com.helper", "credential.https://gist.github.com.helper")
TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
# A line of a .env file that sets something of the block, as Hermes reads it: also with `export`, or a name in quotes.
SETS = re.compile(rf"(?m)^[\s\ufeff]*(?:export[^\S\n]+)?'?({'|'.join(TOKENS)}|SSH_ASKPASS|SSH_AUTH_SOCK|GIT_TERMINAL_PROMPT|GIT_ASKPASS|GIT_SSH_COMMAND"
                  r"|GH_CONFIG_DIR|DBUS_SESSION_BUS_ADDRESS|GIT_CONFIG_\w+)'?[^\S\n]*=")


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
        env["GIT_CONFIG_PARAMETERS"] += "".join(f" '{key}='" for key in HELPERS)
    for name in (*TOKENS, "SSH_ASKPASS", "SSH_AUTH_SOCK"):
        env.pop(name, None)
    # GIT_ASKPASS is empty and not removed, because Git would then ask the program in core.askPass. gh asks the keyring
    # of the desktop even with an empty folder, and without the address of the bus it would look for the bus itself.
    # Git starts GIT_SSH_COMMAND before GIT_SSH and before core.sshCommand, also one from `git -c`. So Git over SSH fails.
    env.update(GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GIT_SSH_COMMAND="false", GH_CONFIG_DIR=str(folder or empty_folder()),
               DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null")
    return env


def env_file_keeps_block(path):
    """End the start if this .env file sets a variable of the block, because a program that reads it later would undo the
    block. The error has the names and never a value. A line inside a longer quoted value counts too, on the safe side."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return
    try:  # the same steps as in Hermes
        text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    except UnicodeDecodeError:
        text = raw.removeprefix(b"\xef\xbb\xbf").decode("latin-1")
    if names := sorted(set(SETS.findall(text.replace("\0", "").replace("\r", "\n")))):
        raise ValueError(f"No start without the GitHub sign-in, because {path} sets {', '.join(names)}. Remove that there")


def env_files(home):
    """Each .env file that Hermes reads when it starts with this folder as its HERMES_HOME. Without the folder there is
    nothing to look at, and that is a fault and not a clean result."""
    hermes = Path.home() / ".hermes"
    if not home.is_dir():
        raise ValueError(f"No start without the GitHub sign-in, because this folder of Hermes is missing: {home}")
    return [home / ".env", home / ".op.env", hermes / "hermes-agent/.env",
            Path(os.environ.get("HERMES_AGENT_DIR") or hermes / "hermes-agent") / ".env"]


def env_files_keep_block(home):
    """The same for each of these files."""
    for path in env_files(home):
        env_file_keeps_block(path)


def look_at_env_files():
    """Name all files that would stop a start with ~/.hermes or with one of its profiles. See docs/orca-fleet.md."""
    hermes, bad = Path.home() / ".hermes", 0
    try:
        homes = [hermes, *(path for path in sorted(hermes.glob("profiles/*")) if path.is_dir())]
        paths = dict.fromkeys(path for home in homes for path in env_files(home))  # each one once
    except (OSError, ValueError) as error:
        print(error)
        return 1
    for path in paths:
        try:
            env_file_keeps_block(path)
        except (OSError, ValueError) as error:  # one that cannot be read would stop a start too
            print(error)
            bad = 1
    if not bad:
        print("No .env file of Hermes sets a variable of the block")
    return bad


if __name__ == "__main__":  # an install makes the folder, before a service needs it
    if sys.argv[1:] == ["--env-files"]:
        sys.exit(look_at_env_files())
    try:
        empty_folder()
    except (OSError, ValueError) as error:
        sys.exit(f"git-sign-in: {error}")
