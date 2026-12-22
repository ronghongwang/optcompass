# 部署到 Linux（AMD／Intel x86-64）

程式只用 Python 標準函式庫，沒有要編譯的套件，ARM 與 x86-64 用同一份程式碼。以下以 Ubuntu 24.04 為例（內建 Python 3.12，這是最低版本）。

兩種方式擇一：**systemd** 最簡單；主機上已經有 Docker 就用 **Docker**。

## 1. 搬移檔案

`data/`（行情與前向紀錄）和 `.env`（金鑰）不在 Git 裡，要一起複製。

1. 先停掉 Mac 上的系統，避免複製到寫一半的資料庫。
2. 在 Linux 建立資料夾：

   ```bash
   sudo mkdir -p /opt/optcompass && sudo chown "$USER" /opt/optcompass
   ```

3. 在 Mac 的專案資料夾執行，`使用者@主機` 換成你的 Linux 帳號與位址：

   ```bash
   rsync -av --exclude __pycache__ --exclude .git --exclude .claude --exclude .pytest_cache ./ 使用者@主機:/opt/optcompass/
   ```

> 複製完成後**不要再啟動 Mac 上的系統**：兩台同時跑會重複發 Telegram，前向紀錄也會分散。

## 2A. 用 systemd 啟動

```bash
python3 --version && sudo apt install -y curl
```

```bash
sudo useradd --system --no-create-home optcompass
```

```bash
sudo chown -R optcompass: /opt/optcompass && sudo chmod 600 /opt/optcompass/.env
```

```bash
sudo cp /opt/optcompass/deploy/optcompass.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now optcompass
```

開機會自動啟動，程式意外結束 5 秒後會重啟。看紀錄：

```bash
journalctl -u optcompass -f
```

更新程式：重新執行上面的 `rsync`，但**一定要加上 `--exclude data --exclude .env`**，以免蓋掉主機上的新紀錄，然後 `sudo systemctl restart optcompass`。資料夾擁有者已改成 `optcompass`，更新前先 `sudo chown -R "$USER" /opt/optcompass`，更新後再改回來。

## 2B. 用 Docker 啟動

```bash
cd /opt/optcompass && docker compose up -d --build
```

資料存在主機的 `/opt/optcompass/data`，重建容器不會消失。看紀錄用 `docker compose logs -f`。

## 3. 確認正常

```bash
curl -s http://127.0.0.1:8765/healthz
```

```bash
curl -s http://127.0.0.1:8765/api/playbook | head -c 300
```

第二個指令在交易時段應出現「追蹤中」。交易日結束後，到「工具 → 每週檢討」看當天是不是「完整」。

確認主機不會自動睡眠（桌面版 Linux 預設可能會），以及時間有自動校正：

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

```bash
timedatectl
```

程式固定使用台灣時間，主機設成哪個時區都可以，但時鐘必須準確。

## 4. 從其他裝置觀看

系統預設只接受本機連線，而且**沒有登入機制**，不要直接開放到網際網路。從 Mac 觀看可用 SSH 通道，再開 `http://localhost:8765`：

```bash
ssh -N -L 8765:127.0.0.1:8765 使用者@主機
```

手機建議用 Tailscale 這類私人網路。
