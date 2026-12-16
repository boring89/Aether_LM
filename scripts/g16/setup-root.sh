#!/bin/bash
# Aether on the G16: everything that needs root, in one run (docs/g16-setup.md, docs/m37.md).
# Run once on the G16 as the user who will own the model server:   sudo bash ~/setup-root.sh
# Safe to run again. It downloads the CUDA toolkit (several GB) from NVIDIA's own repository.
set -euo pipefail
OWNER="${SUDO_USER:?run this with sudo from your own account}"
MAC_IP="192.168.0.120"
LAN="192.168.0.0/24"
step() { printf '\n== %s\n' "$*"; }

step "1/8 CUDA toolkit from NVIDIA (the driver that is already installed stays), gcc 14 as a fallback"
if ! dpkg -s cuda-keyring >/dev/null 2>&1; then
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/cuda-keyring.deb" \
    https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2604/x86_64/cuda-keyring_1.1-1_all.deb
  dpkg -i "$tmp/cuda-keyring.deb"
  rm -rf "$tmp"
fi
apt-get update
apt-get install -y cuda-toolkit gcc-14 g++-14 libcurl4-openssl-dev iw
ln -sfn /usr/local/cuda /usr/local/cuda-current 2>/dev/null || true
grep -q '/usr/local/cuda/bin' "/home/$OWNER/.bashrc" ||
  echo 'export PATH=/usr/local/cuda/bin:$PATH' >> "/home/$OWNER/.bashrc"

step "2/8 /srv/aether for the model, its key and llama.cpp"
mkdir -p /srv/aether/models
chown -R "$OWNER:$OWNER" /srv/aether

step "3/8 the model server as a service (enabled; started once llama.cpp is built)"
cat > /etc/systemd/system/aether-model.service <<UNIT
[Unit]
Description=Aether model server (llama.cpp)
After=network-online.target
Wants=network-online.target
ConditionPathExists=/srv/aether/llama.cpp/build/bin/llama-server

[Service]
User=$OWNER
ExecStart=/srv/aether/llama.cpp/build/bin/llama-server -m /srv/aether/models/Qwen3.5-9B-Q4_K_M.gguf --mmproj /srv/aether/models/mmproj-Qwen3.5-9B-F16.gguf --jinja -c 8192 -ngl 99 --cache-type-k q8_0 --cache-type-v q8_0 --host 0.0.0.0 --port 8080 --api-key-file /srv/aether/model_api_key --log-verbosity 1 --cache-ram 0 --sleep-idle-seconds 300
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable aether-model
# the owner may stop and start it for CUDA projects without a password, and nothing else
cat > /etc/sudoers.d/aether-model <<SUDO
$OWNER ALL=(root) NOPASSWD: /usr/bin/systemctl start aether-model, /usr/bin/systemctl stop aether-model, /usr/bin/systemctl restart aether-model, /usr/bin/systemctl status aether-model
SUDO
chmod 440 /etc/sudoers.d/aether-model
visudo -cf /etc/sudoers.d/aether-model

step "4/8 firewall: the model only for the Mac, SSH only on the home network"
ufw allow from "$MAC_IP" to any port 8080 proto tcp
ufw allow from "$LAN" to any port 22 proto tcp
ufw --force enable
ufw status numbered

step "5/8 never sleep; closing the lid does nothing (applies fully after the next reboot)"
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
mkdir -p /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/90-aether.conf <<'LID'
[Login]
HandleLidSwitch=ignore
HandleLidSwitchExternalPower=ignore
HandleLidSwitchDocked=ignore
LID
sudo -u "$OWNER" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u "$OWNER")/bus" \
  gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing' 2>/dev/null || true

step "6/8 battery charges to 80 % at most"
# the G16 calls its battery BAT1, others BAT0
echo 'ACTION=="add", SUBSYSTEM=="power_supply", KERNEL=="BAT[0-9]", ATTR{charge_control_end_threshold}="80"' \
  > /etc/udev/rules.d/90-battery-limit.rules
for battery in /sys/class/power_supply/BAT*; do
  echo 80 > "$battery/charge_control_end_threshold" || echo "(could not set it now; the rule applies at boot)"
done

step "7/8 Wi-Fi power saving off (now and after reboots)"
printf '[connection]\nwifi.powersave = 2\n' > /etc/NetworkManager/conf.d/99-aether-wifi-powersave.conf
iw dev wlo1 set power_save off 2>/dev/null || true

step "8/8 security updates install themselves but never reboot"
echo 'Unattended-Upgrade::Automatic-Reboot "false";' > /etc/apt/apt.conf.d/52aether-no-reboot

printf '\nDone. CUDA: '; /usr/local/cuda/bin/nvcc --version | tail -1
echo "Battery limit: $(cat /sys/class/power_supply/BAT*/charge_control_end_threshold)"
echo "Tell Claude it is done; it builds llama.cpp and starts the service from the Mac."
