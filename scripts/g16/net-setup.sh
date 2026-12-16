#!/usr/bin/env bash
# M42 (docs/m42.md §8): the root steps for the VM's internet proxy, run by the user on the G16, one step at a
# time. Each step is idempotent, changes only what it names, and prints its own rollback.
#
#   A1  sudo bash ~/net-setup/net-setup.sh proxy ~/net-setup/netproxy.py ~/net-setup/netproxy.json ~/net-setup/aether-net.service
#       user aethernet, /srv/aether-net, /var/lib/aether-net, /var/log/aether-net, /etc/aether-net,
#       /srv/aether-vm/netflag, the CA (made by aethernet), the service (vsock 3128 only).
#       Changes nothing for the running workshop: no vmctl, no firewall.
#   A2  sudo bash ~/net-setup/net-setup.sh vmctl ~/net-setup/vmctl.py
#       the --net capable aether-vmctl (still VERSION 1), after it was tried against the nettest VM; the old
#       one is kept as /srv/aether-vm/aether-vmctl.m38 and comes back by itself if the new one does not answer.
#   A3  sudo bash ~/net-setup/net-setup.sh firewall ~/net-setup/fw.nft ~/net-setup/aether-net-fw.service
#       optional, separate: aethervm may make no new outbound IP connection. M42 does not depend on it.
#
# The files sit in ych's home, not /tmp. They must belong to the user who runs sudo. The CA is never added to
# any trust store of the G16 (it is trusted only inside the golden-net image); its key stays in
# /var/lib/aether-net/ca/private (0700, aethernet).
set -euo pipefail

die() { echo "net-setup: $*" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
OWNER=${SUDO_USER:?run it with sudo from your own account}
[ "$OWNER" != root ] || die "run it with sudo from your own account, not from a root shell"
[ $# -ge 1 ] || die "usage: net-setup.sh proxy|vmctl|firewall FILES..."
STEP=$1
shift

owned() {   # a regular file (not a link) of the user who ran sudo
  for f in "$@"; do
    [ -f "$f" ] && [ ! -L "$f" ] || die "$f: missing or not a regular file"
    [ "$(stat -c %U "$f")" = "$OWNER" ] || die "$f: not owned by $OWNER"
  done
}

not_link() {
  for d in "$@"; do [ ! -L "$d" ] || die "$d is a symbolic link; refusing"; done
}

case "$STEP" in
proxy)
  [ $# = 3 ] || die "usage: net-setup.sh proxy <netproxy.py> <netproxy.json> <aether-net.service>"
  PROXY=$1 CONFIG=$2 UNIT=$3
  owned "$PROXY" "$CONFIG" "$UNIT"
  head -c 400 "$PROXY" | grep -q 'aether-netproxy' || die "$PROXY: not the aether-netproxy script"
  grep -q '^User=aethernet$' "$UNIT" || die "$UNIT: not the aether-net unit"
  id aethervm >/dev/null 2>&1 || die "aethervm is missing: the M38 VM setup comes first"
  # --service: what the service itself demands when it starts (check_service_config). The household's public
  # address is dynamic, so nobody fills it in: the proxy learns it from the own_address_services of the config
  # (two must agree) and denies it; A1 stops here if the config cannot do that. deny_addresses may be empty.
  # It runs as the user who ran sudo (the owner of both files): aether-netproxy refuses root, every subcommand.
  runuser -u "$OWNER" -- /usr/bin/python3 -I "$PROXY" check-config --service --config "$CONFIG" \
    || die "$CONFIG did not pass aether-netproxy check-config --service (its own message is on the line above)"

  step "A1 1/6 user aethernet (no shell, no password, no extra groups)"
  if ! id aethernet >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir /var/lib/aether-net --shell /usr/sbin/nologin aethernet
  fi
  usermod -p '*' aethernet
  for group in sudo adm lxd kvm aethervm; do
    if id -nG aethernet | tr ' ' '\n' | grep -qx "$group"; then gpasswd -d aethernet "$group"; fi
  done

  step "A1 2/6 the program and its config (root-owned: aethernet cannot change what it runs)"
  install -d -o root -g root -m 0755 /srv/aether-net
  install -o root -g root -m 0755 "$PROXY" /srv/aether-net/aether-netproxy
  install -o root -g root -m 0644 "$CONFIG" /srv/aether-net/netproxy.json

  step "A1 3/6 state and log folders (aethernet), the root flag folder, the netflag folder (aethervm)"
  not_link /var/lib/aether-net /var/log/aether-net /etc/aether-net /srv/aether-vm/netflag
  install -d -o aethernet -g aethernet -m 0755 /var/lib/aether-net
  install -d -o aethernet -g aethernet -m 0755 /var/log/aether-net
  install -d -o root -g root -m 0755 /etc/aether-net
  install -d -o aethervm -g aethervm -m 0755 /srv/aether-vm/netflag

  step "A1 4/6 the CA, made by aethernet (kept if it exists; its key never leaves this machine)"
  # ca/, ca/private (0700) and certs/ (0700) are made by aethernet itself: root never writes inside its folders
  runuser -u aethernet -- /usr/bin/python3 -I /srv/aether-net/aether-netproxy init-ca --config /srv/aether-net/netproxy.json

  step "A1 5/6 the service"
  install -o root -g root -m 0644 "$UNIT" /etc/systemd/system/aether-net.service
  systemctl daemon-reload
  systemctl enable aether-net.service
  systemctl restart aether-net.service
  sleep 5

  step "A1 6/6 check: active, exactly one vsock listener (*:3128), and the own public address learned"
  systemctl --no-pager --lines=5 status aether-net.service || true
  ss -l --vsock
  # times and counts only: the address itself is in no file. "state": "known" within some seconds of the start
  # (until then, and whenever the last agreement is older than an hour, the proxy answers 503 to everything)
  /usr/bin/python3 -I -c 'import json,sys; s=json.load(open(sys.argv[1])); print("proxy:", s.get("state"), s.get("off_by") or "", "| own address:", json.dumps(s.get("own_address")))' \
    /var/lib/aether-net/status.json || echo "WARNING: no status.json yet"
  echo
  echo "done (A1). The CA certificate for the golden-net build: /var/lib/aether-net/ca/ca.crt"
  echo "rollback: sudo systemctl disable --now aether-net.service"
  ;;

vmctl)
  [ $# = 1 ] || die "usage: net-setup.sh vmctl <vmctl.py>"
  VMCTL=$1
  owned "$VMCTL"
  head -c 400 "$VMCTL" | grep -q 'aether-vmctl' || die "$VMCTL: not the aether-vmctl script"
  [ -d /srv/aether-vm/netflag ] || die "run the proxy step (A1) first"

  step "A2 1/2 keep the running aether-vmctl as aether-vmctl.m38, install the new one"
  if [ ! -e /srv/aether-vm/aether-vmctl.m38 ]; then
    install -o root -g root -m 0644 /srv/aether-vm/aether-vmctl /srv/aether-vm/aether-vmctl.m38
  fi
  install -o root -g root -m 0755 "$VMCTL" /srv/aether-vm/aether-vmctl

  step "A2 2/2 check: it answers info with version 1 as aethervm (else the old one comes back)"
  out=$(runuser -u aethervm -- /srv/aether-vm/aether-vmctl info 2>&1) || true
  echo "$out"
  if ! echo "$out" | grep -Eq '"version": ?1[,}]'; then
    install -o root -g root -m 0755 /srv/aether-vm/aether-vmctl.m38 /srv/aether-vm/aether-vmctl
    die "the new aether-vmctl did not answer; the old one is back"
  fi
  echo
  echo "done (A2)."
  echo "rollback: sudo install -o root -g root -m 0755 /srv/aether-vm/aether-vmctl.m38 /srv/aether-vm/aether-vmctl"
  ;;

firewall)
  [ $# = 2 ] || die "usage: net-setup.sh firewall <fw.nft> <aether-net-fw.service>"
  NFT=$1 UNIT=$2
  owned "$NFT" "$UNIT"
  grep -q '^table inet aether_net {' "$NFT" || die "$NFT: not the aether_net table"
  nft -c -f "$NFT" || die "$NFT does not load"

  step "A3 1/2 the table (its own table; ufw's are not touched)"
  not_link /etc/aether-net
  install -d -o root -g root -m 0755 /etc/aether-net
  install -o root -g root -m 0644 "$NFT" /etc/aether-net/fw.nft
  install -o root -g root -m 0644 "$UNIT" /etc/systemd/system/aether-net-fw.service
  systemctl daemon-reload
  systemctl enable aether-net-fw.service
  systemctl restart aether-net-fw.service

  step "A3 2/2 check: the table is there and aether-vmctl still answers"
  nft list table inet aether_net
  runuser -u aethervm -- /srv/aether-vm/aether-vmctl info || echo "WARNING: aether-vmctl did not answer"
  echo
  echo "done (A3)."
  echo "rollback: sudo systemctl disable --now aether-net-fw.service   (or: sudo nft delete table inet aether_net)"
  ;;

*)
  die "unknown step $STEP (proxy, vmctl or firewall)"
  ;;
esac
