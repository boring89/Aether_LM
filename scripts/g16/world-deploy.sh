#!/usr/bin/env bash
# M46: copy the world (the Godot project and relay.py) from this checkout to the G16. Run on the Mac.
#
#   scripts/g16/world-deploy.sh --stage     before world-setup.sh: to ~/aether-world (with the setup script)
#   scripts/g16/world-deploy.sh             after it: to /srv/aether-world, then restart the service
#
# No sudo password: the files in /srv/aether-world belong to the login user, and restarting aether-world is
# allowed by /etc/sudoers.d/aether-world. A restart ends a visit in progress; the world's state and clock stay.
set -euo pipefail
HOST="${AETHER_G16:-ych@192.168.0.249}"
HERE="$(cd "$(dirname "$0")/../.." && pwd)"
FILES=(project.godot main.tscn main.gd server.gd world.gd body.gd ragdoll.gd gait.json world.json)
SSH=(ssh -o BatchMode=yes "$HOST")

if [ "${1:-}" = "--stage" ]; then
  "${SSH[@]}" 'mkdir -p ~/aether-world/world ~/aether-world/setup'
  (cd "$HERE/godot/world" && scp -q "${FILES[@]}" "$HOST:aether-world/world/")
  scp -q -p "$HERE/src/aether/world/relay.py" "$HOST:aether-world/relay.py"
  scp -q "$HERE/scripts/g16/world-setup.sh" "$HOST:aether-world/setup/world-setup.sh"
  if [ -f "$HOME/.ssh/aether-world.pub" ]; then
    scp -q "$HOME/.ssh/aether-world.pub" "$HOST:aether-world/setup/aether-world.pub"
  else
    echo "note: ~/.ssh/aether-world.pub does not exist yet; world-setup.sh needs it"
  fi
  echo "staged in ~/aether-world on $HOST"
  exit 0
fi

(cd "$HERE/godot/world" && scp -q "${FILES[@]}" "$HOST:/srv/aether-world/world/")
scp -q -p "$HERE/src/aether/world/relay.py" "$HOST:/srv/aether-world/relay.py"
"${SSH[@]}" 'sudo -n /usr/bin/systemctl restart aether-world && sleep 4 && systemctl is-active aether-world && ss -ltn | grep -c ":7471 "'
# a script that does not compile leaves the service "active" and deaf: look for it (M49 found this the hard way)
if "${SSH[@]}" 'journalctl _PID=$(systemctl show -p MainPID --value aether-world) --no-pager 2>/dev/null | grep -m3 -E "SCRIPT ERROR|Parse Error"'; then
  echo "deployed, but the world's scripts have errors (above): it is NOT serving" >&2
  exit 1
fi
echo "deployed and restarted"
