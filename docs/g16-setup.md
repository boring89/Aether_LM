# 把模型搬到 G16（Ubuntu 24.04 Desktop）：設定步驟

**目標**：G16 改裝 Ubuntu Desktop，主要跑模型伺服器，偶爾也跑你自己的 CUDA 專案。Aether 本身留在 Mac。

**最重要的原則**：畫面交給 Intel 內顯來畫，4060 只拿來算。這樣桌面環境就不會佔用 4060 的顯示記憶體，8 GB 幾乎全部留給模型。

**分工**：Mac 這邊的程式已經準備好（M37）。第 0 到第 3 步需要你在 G16 前面操作；第 3 步做完、SSH 能連上之後，其餘步驟我可以在你同意後，從 Mac 連進去替你做。

**以下會用到的名稱和位址**
- Mac 的 IP：`192.168.0.120`
- `G16的IP`：換成 G16 實際的 IP
- `你的帳號`：換成你安裝時建立的使用者名稱

## 0. 清空 Windows 之前（在 Windows 裡做）

1. 備份 Windows 裡要留的東西。這一步做完，Windows 就會整個消失。
2. 用 MyASUS 把 BIOS 更新到最新版。
3. 在 Armoury Crate 把顯示模式設成「**標準**」（混合模式）。
   - **不要用「Eco」**：Eco 會在韌體層關掉獨立顯卡，裝了 Linux 之後就看不到 4060。
   - **也不要用「Ultimate」**：Ultimate 會讓 4060 負責畫桌面，桌面就會佔掉幾百 MB 的顯示記憶體。
4. 下載 Ubuntu 24.04 LTS Desktop 的 ISO，用 Rufus 做成開機 USB。

## 1. 安裝 Ubuntu Desktop

1. 從 USB 開機。安裝時：
   - 選「清除磁碟並安裝 Ubuntu」。
   - 可以勾「安裝顯示卡與 Wi-Fi 的第三方軟體」。
   - 如果有開安全開機，安裝程式會要你設一組密碼，重開機時登記 MOK 會用到。
2. 裝好後，打開終端機，安裝 SSH 伺服器（Desktop 版預設沒有）：

```bash
sudo apt update && sudo apt install -y openssh-server
```

3. 在路由器替 G16 保留固定 IP（DHCP 保留）。順便也替 Mac 保留一個。

## 2. NVIDIA 驅動與 CUDA

在 G16 上執行：

```bash
sudo apt update && sudo apt full-upgrade -y
sudo ubuntu-drivers install
sudo prime-select on-demand
sudo reboot
```

- 如果有開安全開機，重開時會出現藍色的 MOK 畫面：選 Enroll MOK，輸入剛才安裝時設定的密碼。
- 重開後執行 `nvidia-smi`，要能看到 RTX 4060，而且下方的程式列表裡，不應該有 `gnome-shell` 或 `Xorg` 佔用大量記憶體（`on-demand` 會讓桌面用 Intel 內顯來畫）。

接著安裝 CUDA 工具包。llama.cpp 和你自己的專案都會用到它；用 NVIDIA 官方的套件來源，版本比 Ubuntu 內建的新：

```bash
wget https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64/cuda-keyring_1.1-1_all.deb
sudo dpkg -i cuda-keyring_1.1-1_all.deb && sudo apt update
sudo apt install -y cuda-toolkit-12-8 build-essential cmake git libcurl4-openssl-dev
echo 'export PATH=/usr/local/cuda/bin:$PATH' >> ~/.bashrc
```

## 3. 讓 Mac 用金鑰連進來

在 **Mac** 執行：

```bash
ssh-copy-id 你的帳號@G16的IP
```

確認 `ssh 你的帳號@G16的IP` 不用輸入密碼就能登入後，回到 **G16**，把密碼登入關掉：

```bash
sudo sed -i 's/^#\?PasswordAuthentication .*/PasswordAuthentication no/' /etc/ssh/sshd_config && sudo systemctl restart ssh
```

做到這裡，就可以把 G16 的 IP 告訴我。接下來的步驟我可以從 Mac 連進去替你做，你也可以自己照著做。

## 4. 編譯 llama.cpp

在 G16 執行：

```bash
sudo mkdir -p /srv/aether/models && sudo chown -R $USER /srv/aether
git clone https://github.com/ggml-org/llama.cpp /srv/aether/llama.cpp
cd /srv/aether/llama.cpp && git checkout b12977
cmake -B build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 && cmake --build build -j --config Release
```

- `b12977` 是 Mac 正在用的版本，兩邊用同一版。
- 編譯大約需要 10 到 20 分鐘。

## 5. 模型和金鑰

在 **Mac** 產生金鑰。金鑰只存在電腦裡，不會出現在對話中：

```bash
mkdir -p ~/.config/aether && python3 -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.config/aether/model_api_key && chmod 600 ~/.config/aether/model_api_key
```

在 **Mac** 用 SSH 把模型檔和金鑰傳到 G16：

```bash
scp ~/models/Qwen3.5-9B-Q4_K_M.gguf ~/models/mmproj-Qwen3.5-9B-F16.gguf 你的帳號@G16的IP:/srv/aether/models/
scp ~/.config/aether/model_api_key 你的帳號@G16的IP:/srv/aether/model_api_key
```

在 **G16** 鎖住金鑰的權限，並確認模型檔完整：

```bash
chmod 600 /srv/aether/model_api_key
sha256sum /srv/aether/models/*.gguf
```

雜湊值必須跟下面完全一樣：

- `Qwen3.5-9B-Q4_K_M.gguf`：`03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8`
- `mmproj-Qwen3.5-9B-F16.gguf`：`f70dc3509053962b0d0d3ee8a7eacebf5d60aa560cad78254ae8698516ae029f`

## 6. 模型伺服器設成系統服務（開機自動啟動，當掉自動重啟）

在 G16 執行：

```bash
sudo tee /etc/systemd/system/aether-model.service >/dev/null <<EOF
[Unit]
Description=Aether model server (llama.cpp)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
ExecStart=/srv/aether/llama.cpp/build/bin/llama-server -m /srv/aether/models/Qwen3.5-9B-Q4_K_M.gguf --mmproj /srv/aether/models/mmproj-Qwen3.5-9B-F16.gguf --jinja -c 8192 -ngl 99 --cache-type-k q8_0 --cache-type-v q8_0 --host 0.0.0.0 --port 8080 --api-key-file /srv/aether/model_api_key --sleep-idle-seconds 300
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload && sudo systemctl enable --now aether-model
```

- 用 `journalctl -u aether-model -f` 可以看伺服器的紀錄。
- 如果紀錄出現顯卡記憶體不足（out of memory），在 `ExecStart` 那一行最後加上 `--no-mmproj-offload`。

## 7. 防火牆、闔蓋、睡眠、電池

在 G16 執行：

```bash
# 防火牆：模型只讓 Mac 連；SSH 只開放給家裡的區網
sudo ufw allow from 192.168.0.120 to any port 8080 proto tcp
sudo ufw allow from 192.168.0.0/24 to any port 22 proto tcp
sudo ufw enable

# 桌面的電源設定：插電時不自動睡眠、闔上螢幕不做任何事
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing'
gsettings set org.gnome.settings-daemon.plugins.power lid-close-ac-action 'nothing' 2>/dev/null || true

# 闔上螢幕不睡眠，並完全關掉睡眠和休眠
sudo sed -i 's/^#\?HandleLidSwitch=.*/HandleLidSwitch=ignore/; s/^#\?HandleLidSwitchExternalPower=.*/HandleLidSwitchExternalPower=ignore/; s/^#\?HandleLidSwitchDocked=.*/HandleLidSwitchDocked=ignore/' /etc/systemd/logind.conf
sudo systemctl restart systemd-logind
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

# 電池最多充到 80%：長期插電的筆電，電池滿充久了容易膨脹
echo 'ACTION=="add", SUBSYSTEM=="power_supply", KERNEL=="BAT0", ATTR{charge_control_end_threshold}="80"' | sudo tee /etc/udev/rules.d/90-battery-limit.rules
echo 80 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold

# 關掉 Wi-Fi 省電：省電模式會讓閒置後的第一個封包慢上幾百毫秒（有接網路線就不需要）
printf '[connection]\nwifi.powersave = 2\n' | sudo tee /etc/NetworkManager/conf.d/99-aether-wifi-powersave.conf
sudo systemctl restart NetworkManager

# 自動安裝安全更新，但不自動重開機（Desktop 版已內建 unattended-upgrades）
echo 'Unattended-Upgrade::Automatic-Reboot "false";' | sudo tee /etc/apt/apt.conf.d/52aether-no-reboot
```

如果你的區網不是 `192.168.0.x`，把第二行的 `192.168.0.0/24` 改成你的網段。

## 8. 從 Mac 測試

```bash
curl -s -H "Authorization: Bearer $(cat ~/.config/aether/model_api_key)" http://G16的IP:8080/health
curl -s -o /dev/null -w "%{http_code}\n" http://G16的IP:8080/v1/models
```

第一行要回 `{"status":"ok"}`；第二行沒帶金鑰，要回 `401`。兩個都對，就可以把 Aether 切過去（我來做）。

## 桌面版要注意的

- 模型伺服器是系統服務，不需要登入桌面就會啟動。G16 重開後停在登入畫面也沒關係。
- 「軟體更新」視窗跳出來時可以照常更新。核心或驅動更新後，它會提示要重開機：挑你方便的時間重開。重開期間 Aether 會改用 Mac 的模型。
- 驅動更新後如果 `nvidia-smi` 失效（偶爾會發生），重開一次通常就好；不行的話，執行 `sudo ubuntu-drivers install` 再重開。
- 闔上螢幕時，畫面會關掉，但電腦繼續跑。

## 跑你自己的 CUDA 專案時

模型伺服器平常佔掉約 7 GB 顯示記憶體，所以先把它停掉，跑完再開回來：

```bash
sudo systemctl stop aether-model     # 先讓出 GPU
# … 跑你的專案 …
sudo systemctl start aether-model    # 跑完開回來
```

停掉的期間：
- Aether 幾秒內就會改用 Mac 本機的模型，兩分鐘後 Mac 的模型伺服器會自動啟動。
- 如果那時你剛好也在用 Mac 的 GPU，Aether 會先暫停，等 G16 回來。

開回來之後兩分鐘內，Aether 會切回 G16，Mac 的本機模型也會關掉。

## 切過去之後會怎樣（我來做）

- Aether 先找 G16 的模型。G16 連不上時，幾秒內改用 Mac 本機的模型。
- G16 連續兩分鐘有回應，Mac 的本機模型就關掉，把約 3.5 GB 記憶體和 GPU 還給你。
- 要切回只用 Mac，把 launchd 設定裡的兩個環境變數拿掉，再重啟就好。
