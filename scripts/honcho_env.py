"""Runs that no person typed. Hermes hands their author on, and Honcho, the long-term memory, does not save them."""
from git_sign_in import without_sign_in

AUTHOR = '{"name":"automated run","is_bot":true}'  # no id: with one, Honcho would keep a session for it


def automated_env(env=None):
    """The environment for `hermes chat` without a person, and without a GitHub sign-in. See docs/honcho.md."""
    return dict(without_sign_in(env), HERMES_TURN_AUTHOR=AUTHOR)
