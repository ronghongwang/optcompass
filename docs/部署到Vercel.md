# 部署到 Vercel

網址：https://optcompass.vercel.app （專案 `chip-team1/optcompass`，Hobby 方案，要用 Vercel 帳號登入才能看）

Vercel 只負責**網站與查詢**。它沒有常駐程式和永久硬碟，所以下列工作仍要由執行 `server.py` 的電腦或 Linux 主機負責：

- 盤中連續追蹤與 Telegram 提醒
- 前向紀錄（每週檢討在 Vercel 上只顯示部署當時的快照）
- 盤中每分鐘的選擇權快照（Vercel 改用 FinMind 逐筆成交，開著網頁時約每 10 分鐘更新）

## 設定金鑰（只做一次）

在專案資料夾執行，金鑰從 `.env` 讀取，不會顯示出來：

```bash
sed -n 's/^FINMIND_TOKEN=//p' .env | tr -d "\"'\n" | npx vercel@latest env add FINMIND_TOKEN --environment production --sensitive --scope chip-team1
```

## 更新網站

金鑰、程式或歷史資料有變動都要重新部署。先產生資料快照（不會改動 `data/`）：

```bash
python3 deploy/vercel_seed.py
```

```bash
npx vercel@latest deploy --prod --scope chip-team1
```

不要把專案接上 GitHub 自動部署：`seed/` 不進版控，自動部署的版本會沒有歷史資料。

「Vercel Authentication」要維持在 All Deployments；網站本身沒有登入機制，關掉後任何人都能使用你的 FinMind 額度。
