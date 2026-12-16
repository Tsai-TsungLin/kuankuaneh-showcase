# Postman

`kuankuaneh.postman_collection.json`：展示版 API 的 Postman Collection（v2.1），共 40 個請求、91 個斷言，直接匯入就能用。整份依序跑完全綠，清單 id 每次隨機產生，可以重複跑。

## 怎麼用

1. 先把服務起來，**一定要 `DEV_LOGIN=1`**（假登入，沒開時 `/api/auth/dev-login` 回 404）：
   ```bash
   docker compose up -d --build          # repo 根目錄，Go 版在 :8080
   # 或
   cd golang && DEV_LOGIN=1 go run ./cmd/server
   ```
2. Postman → **Import** → 選 `postman/kuankuaneh.postman_collection.json`。
3. 在 Collection 上按 **Run**（Collection Runner）整份跑；或逐一點開請求送出，但要先送「1 核心流程 → 登入 alice / 登入 bob」拿 token。

## 變數（Collection variables）

| 變數 | 預設 | 誰寫入 | 用途 |
|---|---|---|---|
| `baseUrl` | `http://localhost:8080` | 你 | 改成 `http://localhost:8000` 就是打 Python 版（`python` 分支），兩邊 API 一致 |
| `aliceToken`、`bobToken` | 空 | 「登入 alice／bob」的 test script | 之後請求的 `Authorization: Bearer …` |
| `listId`、`bobListId`、`quotaListId`、`conflictListId` | 空 | 各自的 pre-request script | 每次隨機產生（`trip-` 開頭）。刪除過的 id 不能再建立，所以不能寫死 |
| `listVersion`、`conflictVersion` | 空 | 建立／更新的 test script | 清單目前版本（`updatedAt`），下一次 PUT 的 `?base=` |
| `nowMs`、`quotaBody` | 空 | pre-request script | 送出時的毫秒時間、額度測試的 body |

## 執行順序與內容

| 資料夾 | 請求數 | 內容 |
|---|---|---|
| `0 健康檢查` | 1 | `/healthz`、安全標頭、`X-Request-Id` |
| `1 核心流程` | 11 | 登入 alice、bob → `/api/me` → 公版清單 → 建立清單（201）→ 查詢 → 打包進度 → 帶 base 更新（版本 +1）→ 列表 → 刪除 → 刪除後查詢 404 |
| `2 業務規則` | 8 | bob 看公版清單只拿到預覽、沒買付費專區 403、即將推出 403、不存在的專區 400、免費專區 201、自訂物品超過 25 種 400、刪除後 PUT 410 |
| `3 異常` | 20 | 格式錯誤、缺 base、id 格式錯、id 與網址不一致、名稱空白（400）；重複建立、舊 base（409）；bob 讀 alice 的清單與進度（404）；未登入、偽造 token、不存在的帳號（401）；跨站 Origin／Sec-Fetch-Site（403）；不存在的路由 404、錯誤方法 405 |

`2`、`3` 依賴 `1` 存下的 token（`2` 的「刪除後 PUT 410」也用 `1` 刪掉的那份清單），所以整份從頭跑。每個資料夾自己建立的清單在最後刪掉，重複跑不會累積清單。

## 用 newman 在命令列跑

```bash
npx -y newman run postman/kuankuaneh.postman_collection.json \
  --env-var baseUrl=http://localhost:8080
```

## 實際執行結果

Go 版以 `DEV_LOGIN=1 ADDR=:18080 go run ./cmd/server` 啟動（新的空資料庫），執行
`npx -y newman run postman/kuankuaneh.postman_collection.json --env-var baseUrl=http://localhost:18080 --reporters cli --color off`，newman 結束碼 0。輸出摘錄：

```
┌─────────────────────────┬─────────────────┬────────────────┐
│                         │        executed │         failed │
├─────────────────────────┼─────────────────┼────────────────┤
│              iterations │               1 │              0 │
├─────────────────────────┼─────────────────┼────────────────┤
│                requests │              40 │              0 │
├─────────────────────────┼─────────────────┼────────────────┤
│            test-scripts │              40 │              0 │
├─────────────────────────┼─────────────────┼────────────────┤
│      prerequest-scripts │               5 │              0 │
├─────────────────────────┼─────────────────┼────────────────┤
│              assertions │              91 │              0 │
├─────────────────────────┴─────────────────┴────────────────┤
│ total run duration: 411ms                                  │
├────────────────────────────────────────────────────────────┤
│ total data received: 8.05kB (approx)                       │
├────────────────────────────────────────────────────────────┤
│ average response time: 1ms [min: 1ms, max: 9ms, s.d.: 1ms] │
└────────────────────────────────────────────────────────────┘
```

| 項目 | 結果 |
|---|---|
| 請求數 | 40，失敗 0 |
| 斷言數 | 91，失敗 0 |
| 同一個服務、不重啟再跑第二次 | 40 請求／91 斷言，失敗 0（清單 id 隨機，可重複跑） |
| 跑完後資料庫裡剩下的清單 | 0 份（各資料夾的收尾請求已刪掉） |

注意：假登入有限流（同一個 IP 每秒 1 次、最多連續 10 次），整份 collection 每跑一次登入 3 次；短時間連續跑超過 3 次可能撞到 429，等幾秒再跑即可。
