#!/usr/bin/env bash
# Steps 2-5 of docs/vm-g16-plan.md, run ONCE on the G16 by the user (12-13):
#
#   sudo bash ~/vm-setup/vm-setup.sh <mac-ip> ~/vm-setup/aether-vm.pub ~/vm-setup/vmctl.py
#
# (the files sit in ych's home, not /tmp: once aethervm exists it could put its own file at a /tmp path)
#
# It installs qemu (about 26 MB from the Ubuntu archive), creates the unprivileged user `aethervm` that will run
# the VM, lays out /srv/aether-vm (what every boot trusts belongs to root; aethervm may write only run/, work/ and
# snapshots/), lets aethervm use /dev/kvm and /dev/vhost-vsock through the kvm group (both are root:kvm 0660 here,
# so no udev rule is needed), and installs the Mac's dedicated key so that it can only run aether-vmctl, only
# from the Mac's address, with no shell, no forwarding and no pty. It downloads no VM image and starts no VM.
# Running it again changes nothing that is already right.
set -euo pipefail

die() { echo "vm-setup: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run it with sudo"
[ $# = 3 ] || die "usage: sudo bash vm-setup.sh <mac-ip> <public-key-file> <vmctl.py>"
MAC_IP=$1 PUB=$2 VMCTL=$3

[[ $MAC_IP =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "not an IPv4 address: $MAC_IP"
[ -f "$PUB" ] && [ "$(wc -l < "$PUB")" -le 1 ] || die "$PUB: one public key expected"
KEY=$(tr -d '\n' < "$PUB")
[[ $KEY =~ ^ssh-ed25519\ [A-Za-z0-9+/]+=*(\ [A-Za-z0-9._@-]*)?$ ]] || die "$PUB: not one ssh-ed25519 public key"
[ -f "$VMCTL" ] || die "$VMCTL: missing"
head -c 200 "$VMCTL" | grep -q 'python3' || die "$VMCTL: not the aether-vmctl script"
for f in "$PUB" "$VMCTL"; do
  [ "$(stat -c %U "$f")" = "${SUDO_USER:-root}" ] || die "$f: not owned by ${SUDO_USER:-root}"
done

echo "== 1/5 packages (qemu-system-x86 qemu-utils ovmf mtools, ~26 MB)"
apt-get install -y --no-install-recommends qemu-system-x86 qemu-utils ovmf mtools

echo "== 2/5 user aethervm"
if ! id aethervm >/dev/null 2>&1; then
  # a shell is needed for sshd to run the forced command
  useradd --system --no-create-home --home-dir /var/lib/aethervm --shell /bin/sh aethervm
fi
# no password can ever match '*'; unlike a '!' lock, sshd still accepts the key with it whatever UsePAM says
usermod -p '*' aethervm
usermod -aG kvm aethervm
for group in sudo adm lxd; do
  if id -nG aethervm | tr ' ' '\n' | grep -qx "$group"; then gpasswd -d aethervm "$group"; fi
done

echo "== 3/5 /srv/aether-vm"
install -d -o root -g root -m 0755 /srv/aether-vm /srv/aether-vm/images
for dir in run work snapshots; do install -d -o aethervm -g aethervm -m 0700 "/srv/aether-vm/$dir"; done
install -o root -g root -m 0755 "$VMCTL" /srv/aether-vm/aether-vmctl

echo "== 4/5 vhost_vsock at boot"
echo vhost_vsock > /etc/modules-load.d/aether-vm.conf
modprobe vhost_vsock

echo "== 5/5 the Mac's key: only aether-vmctl, only from $MAC_IP"
HOME_DIR=$(getent passwd aethervm | cut -d: -f6)
[ "$HOME_DIR" = /var/lib/aethervm ] || die "aethervm's home is $HOME_DIR, expected /var/lib/aethervm"
# 12-13 (review): root owns the home, .ssh and the key. Owned by aethervm, code that escaped the VM could loosen
# the key, or plant a symlink that a rerun of this script (as root) would follow into /etc/sudoers.d.
install -d -o root -g root -m 0755 "$HOME_DIR"
rm -rf -- "$HOME_DIR/.ssh"
install -d -o root -g root -m 0755 "$HOME_DIR/.ssh"
printf 'from="%s",command="/srv/aether-vm/aether-vmctl",restrict %s\n' "$MAC_IP" "$KEY" > "$HOME_DIR/.ssh/authorized_keys"
chmod 0644 "$HOME_DIR/.ssh/authorized_keys"

echo
echo "done. aethervm: $(id aethervm)"
ls -ld /srv/aether-vm /srv/aether-vm/* /dev/kvm /dev/vhost-vsock
echo "suggested, not done here: 'sudo gpasswd -d ych lxd' (LXD is not installed; the group would make ych root-equivalent if it ever were)"
