# 展示步驟

款款欸（行李小助手）的展示分四段：核心流程、異常處理、最有價值的設計、未解決的問題。每段都寫了操作步驟、對應的截圖，以及用 Postman 或 curl 重現的方法。

## 準備

| 項目 | 說明 |
|---|---|
| 正式站 | https://kuankuaneh.relexes.com ，不用登入就能走完核心流程 |
| 本機（看登入後的畫面） | 在正式專案目錄執行 `DEV=1 DATA_DIR=./.dev ADDR=:8096 go run ./cmd/kuankuana`。DEV 模式多開一支 `POST /auth/dev/login`，可以模擬 LINE／Google／Apple 登入 |
| Postman | 匯入 `postman/kuankuaneh.postman_collection.json`，資料夾「1 核心流程」「2 業務規則」「3 異常」對應下面三段 |
| curl 共用設定 | 見下方程式區塊 |

```bash
B=http://localhost:8096
UA='Mozilla/5.0'          # 伺服器會擋沒有瀏覽器 User-Agent 的統計請求，統一帶上
J=/tmp/kk-cookie.txt      # 存 session cookie

# 模擬登入（只在 DEV=1 時存在）；非 GET 請求要帶同源的 Origin
curl -s -c $J -A "$UA" -H "Origin: $B" -H 'Content-Type: application/json' \
  -X POST $B/auth/dev/login \
  -d '{"provider":"line","sub":"demo-1","name":"示範旅人","mode":"login"}'
# → {"auth":"ok"}
```

本機 DEV 模式沒有設定金流金鑰，所以付費專區會顯示「即將推出」，結帳回 503。付費相關的畫面請看正式站。

## 截圖清單

| 檔案 | 畫面 | 來源 |
|---|---|---|
| `screenshots/01-home.png` | 首頁（手機）：選國內或國外旅遊 | 正式站 |
| `screenshots/02-new-trip.png` | 建立行程：行程名稱、出發日期都是選填，可加入專區 | 正式站 |
| `screenshots/03-checklist.png` | 隨身行李清單：勾了 9 項，進度 30% | 正式站 |
| `screenshots/04-list-overview.png` | 清單總覽：隨身 30 項、托運 57 項，加上托運與隨身的提醒 | 正式站 |
| `screenshots/05-zone-preview.png` | 露營專區預覽：58 項、7 個分類，未購買也能先看 | 正式站 |
| `screenshots/06-plans.png` | 方案頁：單一專區 NT$60、Plus NT$150 | 正式站 |
| `screenshots/07-home-desktop.png` | 首頁（桌機 1440×900） | 正式站 |
| `screenshots/08-my-lists.png` | 登入後的「我的行李清單」：三份清單各自的完成度 | 本機 DEV，假資料 |
| `screenshots/09-shopping-limit.png` | 免費會員建第 4 份購買清單時的上限提示 | 本機 DEV，假資料 |

手機截圖都是 390×844。

---

## 1. 核心流程

**結論**：選類型 → 拿到清單 → 勾選 → 看進度，不用登入，30 秒內可以開始勾。

### 操作步驟

| # | 操作 | 看到什麼 | 截圖 |
|---|---|---|---|
| 1 | 打開首頁，點「國外旅遊」 | 進到建立行程頁 | 01 |
| 2 | 行程名稱輸入「東京五天四夜」，其他不填，點「建立我的行李清單」 | 清單總覽：隨身 30 項、托運 57 項，共 87 項 | 02、04 |
| 3 | 點「隨身行李」，勾「證件＆重要文件」和「金錢＆支付」的物品 | 勾掉的物品劃線，進度變成 9 / 30、30% | 03 |
| 4 | 登入（本機用 DEV 模擬登入），點「我的清單」 | 每份清單的完成度、出發日、購買清單；清單已同步到帳號 | 08 |
| 5 | 全部勾完，點「檢查完成進度」 | 完成頁，可以下載 PDF | — |

### 用 Postman／curl 重現（資料夾「1 核心流程」）

```bash
# 公版清單：分類、物品、專區（未登入也可以讀）
curl -s -A "$UA" $B/api/catalog | head -c 300

# 登入後讀自己的全部資料（清單、常用物品、購買清單）
curl -s -b $J -A "$UA" $B/api/me/data

# 新增或更新一份清單：base=0 表示新建；rev 是這次寫入的 uuid
curl -s -b $J -A "$UA" -H "Origin: $B" -H 'Content-Type: application/json' \
  -X PUT "$B/api/me/lists/<清單 id>?base=0&rev=<uuid>" --data-binary @list.json
# → {"conflict":false,"list":{...,"updatedAt":<新版本>}}
```

---

## 2. 異常處理

**結論**：超過額度、沒登入、沒有權限、跨站請求，都由伺服器擋下，回中文訊息；前端擋只是讓使用者早點知道。

### 操作步驟

| # | 操作 | 看到什麼 | 截圖 |
|---|---|---|---|
| 1 | 以免費會員登入，到「購買清單」建 3 份 | 三份清單出現在列表 | — |
| 2 | 再點「新增購買清單」 | 「已經到上限了」：列出會員的三項上限，提示可以先刪掉用不到的 | 09 |

### 用 Postman／curl 重現（資料夾「3 異常」）

| 情況 | 請求 | 回應 |
|---|---|---|
| 沒登入 | `GET /api/me/data`，不帶 cookie | `401 {"error":"請先登入"}` |
| 免費會員寫入 Plus 功能（自訂分類） | `PUT /api/me/lists/{id}?base=<版本>`，body 的 `customCats` 有一筆 | `400 {"error":"自訂分類與物品備註是 Plus 功能，這台裝置上的新增或修改沒有同步"}` |
| 購買清單超過份數 | 免費會員送第 4 份 `PUT /api/me/shopping/{id}?base=0&shopv=2` | `400`，中文提示超過上限 |
| 跨站請求 | 非 GET 請求帶別的網域當 `Origin` | `403 {"error":"cross-site request blocked"}` |
| 付款未開放 | 本機 DEV `POST /api/pay/checkout` | `503 {"error":"線上付款尚未開放，請稍後再試"}` |

```bash
# 免費會員送自訂分類：伺服器在寫入交易裡再驗一次 Plus
curl -s -b $J -A "$UA" -H "Origin: $B" -H 'Content-Type: application/json' \
  -X PUT "$B/api/me/lists/<清單 id>?base=<目前版本>" \
  --data-binary @list-with-custom-cat.json -w ' HTTP%{http_code}\n'
# → {"error":"自訂分類與物品備註是 Plus 功能，這台裝置上的新增或修改沒有同步"} HTTP400
```

錯誤回應一律是 `{"error":"中文訊息"}`，不會把程式內部的錯誤原文回給前端；細節只寫在伺服器 log。

---

## 3. 最有價值的設計

### 3-1 多裝置同步：版本衝突與三方合併

**結論**：兩台裝置同時改同一份清單，不會互相覆蓋。伺服器用版本號做條件寫入，衝突時把伺服器版本回給前端，由前端做三方合併後再送。

| 環節 | 做法 |
|---|---|
| 版本號 | 每份清單的版本就是伺服器上的 `updatedAt`。每次寫入都嚴格遞增（取「送來的」和「目前 +1」較大者），時鐘不準或同一毫秒連寫也不會撞 |
| 條件寫入 | `PUT /api/me/lists/{id}?base=<版本>`：伺服器版本等於 `base` 才寫；不等就不寫，回 `{"conflict":true,"list":<伺服器版>}`（正式產品回 HTTP 200，讓前端一律走合併流程；本 repo 的展示版改回 409，讓評審用 Postman 一眼看出衝突，見 `docs/api.md`） |
| 三方合併 | 前端拿「上次對齊時的版本」、「本機版本」、「伺服器版本」三份比對：只有一邊改的取那邊；兩邊改同一格取後同步的；刪除自訂物品或專區以刪除為準。合併完帶新版本重送 |
| 逾時重送 | 每次寫入帶 `rev`（uuid），伺服器保留最近 8 筆。請求逾時但其實已寫入時，前端認得出來，不會用舊資料蓋掉別台的修改 |
| 刪除 | 刪整份清單時記一筆刪除紀錄；別台之後送來同一份會回 `deleted:true`，清單不會復活 |

**展示操作**：開兩個瀏覽器（或一般視窗加無痕視窗），用同一個帳號登入；在 A 勾幾項、在 B 改清單名稱，切回 A 後兩邊的修改都在。

**curl 重現**（資料夾「2 業務規則」）：用同一個舊版本號連送兩次，模擬兩台裝置。

```bash
# 裝置 A：用目前版本寫入，成功
curl -s -b $J -A "$UA" -H "Origin: $B" -H 'Content-Type: application/json' \
  -X PUT "$B/api/me/lists/<id>?base=<v>&rev=<uuid-A>" --data-binary @a.json
# → {"conflict":false,"list":{...,"name":"首爾賞楓（裝置 A 改）","updatedAt":<v+1>}}

# 裝置 B：還拿著舊版本 v，被拒絕，拿到 A 寫進去的伺服器版
curl -s -b $J -A "$UA" -H "Origin: $B" -H 'Content-Type: application/json' \
  -X PUT "$B/api/me/lists/<id>?base=<v>&rev=<uuid-B>" --data-binary @b.json
# → {"conflict":true,"list":{...,"name":"首爾賞楓（裝置 A 改）","updatedAt":<v+1>}}
```

### 3-2 付費專區的伺服器端把關

**結論**：沒買的人從 API 拿不到專區內容，改前端也沒用。

| 環節 | 做法 |
|---|---|
| 公版清單 | `GET /api/catalog` 只在專區可用時（免費，或付費且這個人擁有）才回物品。沒擁有的只回名稱、物品數和最多 5 個物品名，物品 id、備註、分類歸屬都沒有 |
| 快取 | 這支回應因人而異，所以是 `Cache-Control: private, no-cache` 加 `Vary: Cookie`。如果誤設成 `public`，CDN 會把付費內容快取給所有人 |
| 預覽 | `GET /api/packs/{id}/preview` 只公開分類名和物品名，內容不因人而異，可以 `public, max-age=60`，另外有限流 |
| 寫入 | Plus 功能（自訂分類、備註）和各種額度，在寫入交易裡再驗一次 |
| 權限入帳 | 只在付款通知驗證成功後才寫入；網站與 App 內購買共用同一張權限表 |

**展示操作**：首頁點「露營專區」看預覽（截圖 05）；建立行程時勾選沒買的專區，會以「預覽」加進清單，不算進度、不印進 PDF。

**curl 重現**（正式站的唯讀 GET，不用登入）：

```bash
# 未登入讀公版清單：專區只有摘要，物品清單裡沒有任何屬於該專區的物品
curl -s -A "$UA" https://kuankuaneh.relexes.com/api/catalog \
  | python3 -c "import json,sys;d=json.load(sys.stdin);p=d['packs'][0];print(p);print('專區物品數:',sum(1 for i in d['items'] if i.get('packId')==p['id']))"
# → {'id': 1, 'name': '寵物專區', 'status': 'paid', 'owned': False, 'itemCount': 33, 'preview': [...5 個名稱]}
# → 專區物品數: 0

curl -sI -A "$UA" https://kuankuaneh.relexes.com/api/catalog | grep -i -E 'cache-control|vary'
# → cache-control: private, no-cache
# → vary: Cookie

curl -sI -A "$UA" https://kuankuaneh.relexes.com/api/packs/1/preview | grep -i cache-control
# → cache-control: public, max-age=60
```

---

## 4. 未解決的問題

| 問題 | 狀態 | 說明 |
|---|---|---|
| 清單不夠個人化 | 未做 | 現在不問天數和同行者，衣物沒有建議數量。想做成選填：填了才依答案藏掉不相關的項目、給數量建議，不填照舊 |
| 網站沒有出發提醒 | 未做 | App 有出發前的本機通知，網站沒有。規劃用瀏覽器推播（Web Push），出發前一天晚上提醒 |
| 清單不能分享給旅伴 | 未做 | 想做唯讀分享連結，加上「複製成我的清單」。難處是付費專區的內容不能因此外流，分享頁只能顯示專區名稱 |
| 退款後的超額資料 | 待決定 | 退款後權限收回，超過免費額度的資料不刪、只是不能再新增，但可以「刪一筆、補一筆」繞過。要不要改成整份唯讀還沒定 |
| 帳號共享 | 待決定 | 目前沒有限制登入裝置數。小額買斷，誤擋正常使用者的代價可能比共享損失高，所以只做了「解除綁定時登出其他裝置」 |
| App 被系統收掉後重開 | 未做 | App 在背景被系統收掉，重開會回到首頁而不是上次的頁面。要改 App 外殼並重新送審 |

**展示時可以這樣講**：每一項都說明「為什麼還沒做」，重點是取捨，不是功能清單。

---

## 展示影片

[`demo.mp4`](demo.mp4)：4 分 31 秒，1280×720，無口白，繁體中文字幕已燒進畫面，另附 [`demo.srt`](demo.srt)。

| 時間 | 段落 | 內容 |
|---|---|---|
| 0:00 | 片頭 | 產品一句話介紹、網站與 App 連結 |
| 0:12 | 核心流程 | 正式站手機尺寸實際操作：首頁 → 建立國外行程 → 勾選物品 → 看進度 → 專區預覽 → 方案頁（不登入、不結帳） |
| 1:06 | API 正常流程 | 本機 Go 服務：登入 → 建立清單 → 查詢 → 進度 → 帶 base 更新 |
| 1:49 | 異常處理 | 越權 404、舊版本寫入 409、沒買的付費專區 403、刪除後寫入 410、格式錯誤 400、跨站請求 403，各附設計理由 |
| 2:52 | 最有價值的設計 | 版本號與樂觀鎖、刪除紀錄、付費內容在伺服器把關（圖解） |
| 3:34 | 兩版一致 | 同一份 Postman collection 跑 Go 與 Python 都全綠、diff_check 139 項 0 差異（錄影當時；審查修正後擴充為 154 項，仍 0 差異） |
| 3:58 | 未解決的問題 | 分享給旅伴、退款後的超額資料、帳號共享 |
| 4:18 | 片尾 | Repo 導覽 |

畫面上的終端機輸出都是實際執行的結果，token 已截短。
