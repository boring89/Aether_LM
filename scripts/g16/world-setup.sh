#!/usr/bin/env bash
# M46: Aether's world as a service on the G16, under its own user. Run ONCE on the G16 by the user:
#
#   sudo bash ~/aether-world/setup/world-setup.sh <mac-ip> ~/aether-world/setup/aether-world.pub
#
# (the files sit in ych's home, not /tmp, as with vm-setup.sh)
#
# It downloads and installs nothing. It creates the unprivileged user `aetherworld`, lays out
# /srv/aether-world, moves the Godot binary, the project and relay.py there from ~/aether-world (they stay
# owned by the invoking user, who can then update the world without sudo; aetherworld can only read them),
# writes the service `aether-world` (sandboxed: loopback only, the data folder the only writable place, cores
# 20-21), lets the invoking user start/stop/restart it without a password (as with aether-model), and installs
# the Mac's dedicated key so that it can only run relay.py, only from the Mac's address.
# Running it again changes nothing that is already right. To undo: see docs/m46.md.
set -euo pipefail

die() { echo "world-setup: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ $# = 2 ] || die "usage: sudo bash world-setup.sh <mac-ip> <public-key-file>"
MAC_IP=$1 PUB=$2
OWNER="${SUDO_USER:?run this with sudo from your own account}"
[ "$OWNER" != root ] || die "run it with sudo from your own account, not as root"
SRC="/home/$OWNER/aether-world"
ROOT=/srv/aether-world
GODOT=Godot_v4.8-stable_linux.x86_64
GODOT_SHA512=$(grep " $GODOT.zip\$" "$SRC/godot/SHA512-SUMS.txt" | cut -d' ' -f1) || true

[[ $MAC_IP =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "not an IPv4 address: $MAC_IP"
[ -f "$PUB" ] && [ "$(wc -l < "$PUB")" -le 1 ] || die "$PUB: one public key expected"
KEY=$(tr -d '\n' < "$PUB")
[[ $KEY =~ ^ssh-ed25519\ [A-Za-z0-9+/]+=*(\ [A-Za-z0-9._@-]*)?$ ]] || die "$PUB: not one ssh-ed25519 public key"
[ "$(stat -c %U "$PUB")" = "$OWNER" ] || die "$PUB: not owned by $OWNER"
for f in "godot/$GODOT" "godot/$GODOT.zip" world/project.godot world/main.gd world/server.gd world/world.gd world/body.gd world/ragdoll.gd world/gait.json \
         world/world.json world/main.tscn relay.py; do
  [ -f "$SRC/$f" ] || die "$SRC/$f: missing (copy the world there first: scripts/g16/world-deploy.sh --stage)"
done
[ -n "$GODOT_SHA512" ] || die "no checksum for $GODOT.zip in $SRC/godot/SHA512-SUMS.txt"
echo "$GODOT_SHA512  $SRC/godot/$GODOT.zip" | sha512sum -c --quiet - || die "the Godot archive does not match its checksum"
unzip -p "$SRC/godot/$GODOT.zip" "$GODOT" | cmp -s - "$SRC/godot/$GODOT" || die "the Godot binary is not the one in the archive"

echo "== 1/5 user aetherworld"
if ! id aetherworld >/dev/null 2>&1; then
  # a shell is needed for sshd to run the forced command
  useradd --system --no-create-home --home-dir /var/lib/aetherworld --shell /bin/sh aetherworld
fi
usermod -p '*' aetherworld   # no password can ever match; sshd still accepts the key
for group in sudo adm lxd kvm video render; do
  if id -nG aetherworld | tr ' ' '\n' | grep -qx "$group"; then gpasswd -d aetherworld "$group"; fi
done

echo "== 2/5 $ROOT (program: $OWNER's, read-only to the service; data: aetherworld's)"
install -d -o root -g root -m 0755 "$ROOT"
install -d -o "$OWNER" -g "$OWNER" -m 0755 "$ROOT/godot" "$ROOT/world"
install -o "$OWNER" -g "$OWNER" -m 0755 "$SRC/godot/$GODOT" "$ROOT/godot/$GODOT"
for f in project.godot main.tscn main.gd server.gd world.gd body.gd ragdoll.gd gait.json world.json; do
  install -o "$OWNER" -g "$OWNER" -m 0644 "$SRC/world/$f" "$ROOT/world/$f"
done
install -o "$OWNER" -g "$OWNER" -m 0755 "$SRC/relay.py" "$ROOT/relay.py"
# readable by everyone here: the event log is for the user to watch, and holds nothing secret
install -d -o aetherworld -g aetherworld -m 0755 "$ROOT/data"

echo "== 3/5 the service"
cat > /etc/systemd/system/aether-world.service <<UNIT
[Unit]
Description=Aether's world (Godot, headless)
ConditionPathExists=$ROOT/godot/$GODOT
ConditionPathExists=$ROOT/world/project.godot

[Service]
User=aetherworld
Group=aetherworld
WorkingDirectory=$ROOT/data
Environment=HOME=$ROOT/data XDG_DATA_HOME=$ROOT/data/.godot-user XDG_CONFIG_HOME=$ROOT/data/.godot-user XDG_CACHE_HOME=$ROOT/data/.godot-user
ExecStart=$ROOT/godot/$GODOT --headless --path $ROOT/world -- --port 7471 --data $ROOT/data/world
Restart=always
RestartSec=10
UMask=0022
# out of the model's and the VM's way: the two low-power cores, low priority, bounded memory
CPUAffinity=20 21
Nice=5
MemoryMax=1G
TasksMax=64
# it may write its data folder and talk to this machine, and nothing else
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$ROOT/data
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
CapabilityBoundingSet=
AmbientCapabilities=
SystemCallArchitectures=native
RestrictAddressFamilies=AF_INET AF_UNIX
IPAddressDeny=any
IPAddressAllow=localhost

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable aether-world
cat > /etc/sudoers.d/aether-world <<SUDO
$OWNER ALL=(root) NOPASSWD: /usr/bin/systemctl start aether-world, /usr/bin/systemctl stop aether-world, /usr/bin/systemctl restart aether-world, /usr/bin/systemctl status aether-world
SUDO
chmod 440 /etc/sudoers.d/aether-world
visudo -cf /etc/sudoers.d/aether-world

echo "== 4/5 the Mac's key: only relay.py, only from $MAC_IP"
HOME_DIR=$(getent passwd aetherworld | cut -d: -f6)
[ "$HOME_DIR" = /var/lib/aetherworld ] || die "aetherworld's home is $HOME_DIR, expected /var/lib/aetherworld"
# root owns the home, .ssh and the key, so the service's user cannot loosen its own key (as for aethervm)
install -d -o root -g root -m 0755 "$HOME_DIR"
rm -rf -- "$HOME_DIR/.ssh"
install -d -o root -g root -m 0755 "$HOME_DIR/.ssh"
printf 'from="%s",command="%s/relay.py",restrict %s\n' "$MAC_IP" "$ROOT" "$KEY" > "$HOME_DIR/.ssh/authorized_keys"
chmod 0644 "$HOME_DIR/.ssh/authorized_keys"

echo "== 5/5 start"
pkill -u "$OWNER" -f "$GODOT --headless --path world" 2>/dev/null || true   # a hand-started test server
systemctl restart aether-world
sleep 3
systemctl --no-pager --lines=5 status aether-world || true

echo
echo "done. aetherworld: $(id aetherworld)"
ls -ld "$ROOT" "$ROOT"/*
ss -ltn | grep ':7471 ' || echo "NOT LISTENING on 7471: see 'journalctl -u aether-world'"
echo "Tell Claude it is done; it checks the service from the Mac."
