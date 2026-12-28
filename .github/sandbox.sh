#!/usr/bin/env bash
# Let a runner start the sandbox of the fleet: the real bwrap, in a scope with limits.
set -euo pipefail
sudo apt-get update -qq && sudo apt-get install -y -qq bubblewrap apparmor-profiles dbus-user-session
# A session gets its limits from the user's service manager, which a runner has only after this.
sudo loginctl enable-linger "$USER"
for _ in $(seq 50); do if test -S "/run/user/$UID/systemd/private"; then break; fi; sleep 0.2; done
XDG_RUNTIME_DIR="/run/user/$UID" systemctl --user start dbus.socket
# Ubuntu 24.04 ships the profile as an extra. Later versions may not, and the tests decide.
extra=/usr/share/apparmor/extra-profiles/bwrap-userns-restrict
if test -f "$extra"; then
  sudo install -m 0644 "$extra" /etc/apparmor.d/
  sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
fi
