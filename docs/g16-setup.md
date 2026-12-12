# 把模型搬到 G16：設定步驟

目標：G16（RTX 4060 Laptop 8 GB、32 GB RAM、Windows）只跑模型伺服器；Aether 本身留在 Mac。
Mac 這邊的程式已經準備好（M37）。下面的步驟做完、測試通過後，告訴我 G16 的 IP，我再把 Aether 切過去。

- Mac 的 IP：`192.168.0.120`。
- 模型檔放在 Mac 的 `~/models/`。
- 以下指令中的 `G16的IP` 都要換成實際的 IP。

## 1. 在 G16 安裝 llama.cpp（需要下載，請你自己操作）

1. 把 NVIDIA 驅動更新到最新版（GeForce Experience 或 NVIDIA App）。
2. 到 GitHub 的 `ggml-org/llama.cpp` → Releases，下載 Windows CUDA 版的兩個 zip：
   - `llama-bXXXXX-bin-win-cuda-12.x-x64.zip`
   - `cudart-llama-bin-win-cuda-12.x-x64.zip`

   Mac 用的是 build 12977，選同一版或更新的版本。
3. 兩個 zip 都解壓到 `C:\aether\llama\`（放在同一個資料夾）。
4. 建立資料夾 `C:\aether\models\`。

## 2. 把模型從 Mac 複製過去（走區網，不用重新下載）

在 **Mac** 的終端機，暫時在區網上分享模型資料夾：

```bash
cd ~/models && python3 -m http.server 8765 --bind 192.168.0.120
```

在 **G16** 的 PowerShell 下載這兩個檔案：

```powershell
cd C:\aether\models
curl.exe -O http://192.168.0.120:8765/Qwen3.5-9B-Q4_K_M.gguf
curl.exe -O http://192.168.0.120:8765/mmproj-Qwen3.5-9B-F16.gguf
Get-FileHash .\Qwen3.5-9B-Q4_K_M.gguf, .\mmproj-Qwen3.5-9B-F16.gguf
```

檢查雜湊值，必須跟下面完全一樣：

- `Qwen3.5-9B-Q4_K_M.gguf`（5.68 GB）：`03B74727A860A56338E042C4420BB3F04B2FEC5734175F4CB9FA853DAF52B7E8`
- `mmproj-Qwen3.5-9B-F16.gguf`（0.92 GB）：`F70DC3509053962B0D0D3EE8A7EACEBF5D60AA560CAD78254AE8698516AE029F`

複製完成後，回到 Mac 按 Ctrl+C，停止分享。

## 3. 金鑰：只有拿著它的 Mac 能用 G16 的模型

在 **Mac** 產生金鑰。金鑰只存在你的電腦裡，不會出現在對話中：

```bash
mkdir -p ~/.config/aether && python3 -c "import secrets; print(secrets.token_urlsafe(32))" > ~/.config/aether/model_api_key && chmod 600 ~/.config/aether/model_api_key
```

把同一把金鑰放到 G16 的 `C:\aether\model_api_key`。檔案只能有這一行，不要有其他內容。

搬金鑰最省事的做法，是用第 2 步的方式傳一次：

1. Mac 上把金鑰複製到一個暫時資料夾，用同樣的指令在那個資料夾開分享。
2. G16 用 `curl.exe -O` 下載。
3. 下載完立刻停止分享，並刪掉 Mac 上的那份副本。

## 4. 啟動模型伺服器

在 **G16** 的 PowerShell 執行：

```powershell
C:\aether\llama\llama-server.exe -m C:\aether\models\Qwen3.5-9B-Q4_K_M.gguf --mmproj C:\aether\models\mmproj-Qwen3.5-9B-F16.gguf --jinja -c 8192 -ngl 99 --cache-type-k q8_0 --cache-type-v q8_0 --host 0.0.0.0 --port 8080 --api-key-file C:\aether\model_api_key --sleep-idle-seconds 300
```

- 參數大多跟 Mac 相同。
- `-ngl 99`：把整個模型放進顯卡。
- `--cache-type-k/v q8_0`：把快取壓縮成 8-bit，讓 8 GB VRAM 放得下。
- 如果出現顯卡記憶體不足（out of memory），再加上 `--no-mmproj-offload`：看圖用的視覺模組會改用 CPU 跑，看圖會變慢一點，但其他部分不受影響。

## 5. 防火牆：只讓 Mac 連進來

1. 先確認 G16 連的 Wi-Fi 在 Windows 裡設成「私人網路」。
2. 用**系統管理員**身分開 PowerShell，執行：

```powershell
New-NetFirewallRule -DisplayName "Aether model" -Direction Inbound -Protocol TCP -LocalPort 8080 -RemoteAddress 192.168.0.120 -Action Allow -Profile Private
```

3. 第一次啟動 llama-server 時，Windows 可能會跳出詢問視窗：只勾「私人網路」。
4. 建議在路由器設定裡，幫 Mac 和 G16 都保留固定 IP（DHCP 保留）。IP 一旦改變，Mac 就會連不上 G16。

## 6. 讓 G16 一直開著

- **電源**：插著電時，螢幕可以關，但「睡眠」設成「永不」；「闔上螢幕」設成「不執行任何動作」。
- **效能**：在 Armoury Crate 選「效能」或「增強」模式；顯示模式不要選只用內顯的「Eco」。
- **開機自動啟動**：在「工作排程器」新增工作，觸發條件設為「登入時」，動作是執行第 4 步的指令。

## 7. 從 Mac 測試

```bash
curl -s -H "Authorization: Bearer $(cat ~/.config/aether/model_api_key)" http://G16的IP:8080/health
curl -s -o /dev/null -w "%{http_code}\n" http://G16的IP:8080/v1/models
```

第一行要回 `{"status":"ok"}`；第二行沒有帶金鑰，要回 `401`。兩個都對，就把 G16 的 IP 告訴我。

## 切過去之後會怎樣（我來做）

- Aether 會先找 G16 的模型。G16 連不上時（闔蓋、睡眠、斷網），幾秒內就改用 Mac 本機的模型。
- G16 連續兩分鐘有回應，Mac 的本機模型就會關掉，把約 3.5 GB 記憶體和 GPU 還給你。
- G16 連續兩分鐘沒回應，Mac 的本機模型就會重新啟動。如果那時你正在用 Mac 的 GPU，Aether 會先暫停活動，等 G16 回來。
- 要切回只用 Mac，把 launchd 設定裡的兩個環境變數拿掉，再重啟就好。
