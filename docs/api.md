# API 規格

展示版共 10 個端點。本文件逐條從 Go 版程式碼讀出（`golang/internal/api/server.go`、`handlers.go`、`golang/internal/lists/lists.go`、`golang/internal/store/store.go`），回應範例是實際用 curl 打出來的結果。Python 版（`python` 分支）的端點、狀態碼與錯誤訊息與這裡相同。

**目錄**

- [§1 共通規則](#1-共通規則)：錯誤格式、標頭、登入、限流、同源、body 上限、逾時
- [§2 端點一覽](#2-端點一覽)
- [§3 健康檢查與公版清單](#3-健康檢查與公版清單)
- [§4 登入](#4-登入)
- [§5 清單](#5-清單)
- [§6 版本與衝突流程](#6-版本與衝突流程)
- [§7 資料形狀](#7-資料形狀)

## 1. 共通規則

### 1.1 錯誤格式

所有錯誤都是 JSON：`{"error":"中文訊息"}`，訊息可以直接顯示給使用者。內部錯誤（資料庫、panic）一律回 `500 {"error":"系統忙碌，請稍後再試"}`，細節只寫進伺服器 log（附 request id），不回給用戶端。

兩種錯誤多帶欄位：

| 狀態碼 | body |
|---|---|
| 409 版本衝突 | `{"error":"這份清單已在其他裝置修改，請合併後再送出","conflict":true,"list":<伺服器上那一份或 null>}` |
| 410 已刪除 | `{"error":"這份清單已經刪除","deleted":true}` |

### 1.2 每個請求都可能遇到的錯誤

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 404 | `找不到` | 路由不存在 |
| 405 | `不支援這個方法` | 路徑存在但方法不對；回應帶 `Allow` 標頭（例如 `GET, HEAD`） |
| 403 | `不接受跨站請求` | 寫入方法（GET／HEAD／OPTIONS 以外）帶 `Sec-Fetch-Site: cross-site`，或帶了 `Origin` 而它的 host 跟請求的 `Host` 不同（含 `Origin: null`）。見 §1.5 |
| 500 | `系統忙碌，請稍後再試` | 內部錯誤或 handler panic（panic 被接住，行程不中斷） |

### 1.3 回應標頭

| 標頭 | 值 | 出現在 |
|---|---|---|
| `X-Request-Id` | 16 個十六進位字元 | 每個回應；同一個值寫進伺服器存取 log，回報問題時可以對 log |
| `X-Content-Type-Options` | `nosniff` | 每個回應 |
| `X-Frame-Options` | `DENY` | 每個回應 |
| `Referrer-Policy` | `no-referrer` | 每個回應 |
| `Content-Type` | `application/json; charset=utf-8` | 每個 JSON 回應 |
| `Cache-Control` | `no-store` | 每個 JSON 回應 |
| `Vary` | `Authorization` | `GET /api/catalog`（內容依登入者擁有的專區而不同） |
| `Allow` | 允許的方法 | 405 |

### 1.4 登入（Bearer token）

- 需要登入的端點帶 `Authorization: Bearer <token>`。token 由 `POST /api/auth/dev-login` 取得，有效 24 小時。
- 前綴必須是 `Bearer `（大小寫相符、一個空白），沒帶或格式不對都當作沒帶。
- 伺服器只存 token 的 SHA-256 雜湊，比對時把收到的 token 雜湊後查表。

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 401 | `請先登入` | 沒帶 `Authorization: Bearer …` |
| 401 | `登入狀態已失效，請重新登入` | token 不存在、已過期或已登出 |

### 1.5 同源檢查（CSRF）

第一道防線是 token 放在 `Authorization` 標頭：瀏覽器不會自動帶，惡意網站無法借用使用者的登入狀態。第二道是同源檢查：寫入方法若帶 `Sec-Fetch-Site: cross-site`，或 `Origin` 的 host 不等於請求的 `Host`，回 `403 不接受跨站請求`。GET／HEAD／OPTIONS 不檢查。Postman、curl 預設不帶 `Origin`，照常放行。

### 1.6 限流

| 對象 | 單位 | 速率 | 連續上限 | 超過時 |
|---|---|---|---|---|
| `POST /api/auth/dev-login` | 連線來源 IP | 每秒 1 次 | 10 次 | `429 嘗試太頻繁，請稍後再試` |
| `PUT`、`DELETE /api/me/lists/{id}` | 登入的帳號 | 每秒 5 次 | 30 次 | `429 操作太頻繁，請稍後再試` |

- IP 只看 TCP 連線來源，**不讀 `X-Forwarded-For`**（用戶端可以偽造）。
- 限流表最多 10000 個來源；滿了先清閒置超過 10 分鐘的，還是滿就隨機淘汰一成，不拒絕新來源（拒絕的話，攻擊者灌滿表就能讓所有人被限流）。

### 1.7 body 上限與逾時

- 有 body 的兩支（dev-login、PUT 清單）上限 64 KiB（65536 bytes），超過回 `413 內容太大`；不是合法 JSON（含 JSON 後面還接著其他內容）回 `400 格式錯誤`。未知欄位會被忽略。
- 伺服器逾時：讀標頭 5 秒、讀整個請求 15 秒、寫回應 15 秒、閒置連線 60 秒。

## 2. 端點一覽

| 方法 | 路徑 | 登入 | 說明 |
|---|---|---|---|
| GET | `/healthz` | 否 | 健康檢查（含資料庫） |
| GET | `/api/catalog` | 選用 | 公版清單；帶 token 時依擁有的專區決定內容 |
| POST | `/api/auth/dev-login` | 否 | 展示用假登入，換 token（需 `DEV_LOGIN=1`） |
| POST | `/api/auth/logout` | 是 | 登出（讓這個 token 失效） |
| GET | `/api/me` | 是 | 目前帳號 |
| GET | `/api/me/lists` | 是 | 我的所有清單 |
| GET | `/api/me/lists/{id}` | 是 | 取一份清單 |
| PUT | `/api/me/lists/{id}?base=<版本>` | 是 | 建立或更新（樂觀鎖） |
| DELETE | `/api/me/lists/{id}` | 是 | 刪除（冪等） |
| GET | `/api/me/lists/{id}/progress` | 是 | 打包進度 |

GET 的路由也接受 HEAD。

## 3. 健康檢查與公版清單

### GET /healthz

登入：否。用 2 秒逾時對資料庫執行 `SELECT 1`。

成功 `200`：

```json
{"status":"ok"}
```

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 503 | `資料庫無法連線` | 資料庫查詢失敗或逾時 |

### GET /api/catalog

登入：選用。沒帶 token 當訪客；帶了就必須有效。

規則（`usable()` 是付費規則的唯一判斷點）：

| 專區狀態 | 可用條件 |
|---|---|
| `free` | 所有人 |
| `paid` | 買過（`user.ownedPacks` 有這個 id） |
| `coming_soon` | 沒有人 |

- 不可用專區的分類與物品**不出現**在 `categories`、`items`；`packs` 裡只給 `itemCount` 與最多 5 個物品名稱的 `preview`（同名只列一次）。可用專區的 `preview` 是空陣列。
- 排序：`packs` 依專區排序值；`categories`、`items` 依排序值再依 id。
- 基本分類的 `packId` 是 `null`。

成功 `200`（alice：擁有寵物專區；節錄，`items` 共 24 筆）：

```json
{
  "bags": [
    {"id":"domestic","name":"國內行李"},
    {"id":"checked","name":"托運行李"},
    {"id":"carryon","name":"隨身行李"}
  ],
  "categories": [
    {"id":1,"bag":"domestic","name":"衣物","packId":null},
    {"id":7,"bag":"domestic","name":"寵物用品","packId":1}
  ],
  "items": [
    {"id":1,"categoryId":1,"name":"上衣"},
    {"id":16,"categoryId":7,"name":"飼料"}
  ],
  "packs": [
    {"id":1,"slug":"pet","name":"寵物專區","status":"paid","priceTwd":149,"owned":true,"usable":true,"itemCount":5,"preview":[]},
    {"id":2,"slug":"dive","name":"潛水專區","status":"free","priceTwd":0,"owned":false,"usable":true,"itemCount":4,"preview":[]},
    {"id":3,"slug":"ski","name":"滑雪專區","status":"coming_soon","priceTwd":0,"owned":false,"usable":false,"itemCount":2,"preview":["雪衣","雪鏡"]}
  ]
}
```

訪客或 bob（沒買）看到的寵物專區：

```json
{"id":1,"slug":"pet","name":"寵物專區","status":"paid","priceTwd":149,"owned":false,"usable":false,"itemCount":5,"preview":["飼料","牽繩","外出籠","便便袋"]}
```

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 401 | `登入狀態已失效，請重新登入` | 帶了 `Bearer` token 但無效或過期 |

## 4. 登入

### POST /api/auth/dev-login

登入：否。展示用假登入：用種子帳號的代號直接換一個 session token。正式產品這裡是 LINE／Google／Apple 登入；展示版換成這支，評審不需要第三方帳號就能測。伺服器沒設 `DEV_LOGIN=1` 時整支回 `404 找不到`，跟不存在的路由一樣。

body：

| 欄位 | 型別 | 限制 |
|---|---|---|
| `handle` | string | 去頭尾空白後 1–32 bytes；種子帳號：`alice`、`bob`、`carol` |

成功 `200`（`expiresAt` 是毫秒時間戳，24 小時後）：

```json
{
  "expiresAt": 1797490121674,
  "token": "<43 字元的 token>",
  "user": {"id":1,"handle":"alice","name":"測試用戶 Alice","code":"KK-DEMO-A1","ownedPacks":[1]}
}
```

token 是 32 bytes 隨機值的 base64url（43 字元）。

| 狀態碼 | 訊息 | 條件（依檢查順序） |
|---|---|---|
| 404 | `找不到` | 伺服器沒開 `DEV_LOGIN=1` |
| 429 | `嘗試太頻繁，請稍後再試` | 同一個 IP 超過限流（§1.6） |
| 413 | `內容太大` | body 超過 64 KiB |
| 400 | `格式錯誤` | body 不是合法 JSON |
| 400 | `帳號代號不正確` | `handle` 空白或超過 32 bytes |
| 401 | `帳號不存在` | 沒有這個代號 |

### POST /api/auth/logout

登入：是。刪除這個 token 的 session，之後用同一個 token 會得到 `401 登入狀態已失效，請重新登入`。不影響同一個帳號的其他 token。

成功 `200`：`{"ok":true}`。錯誤只有 §1.2、§1.4 的共通錯誤。

### GET /api/me

登入：是。

成功 `200`：

```json
{"user":{"id":1,"handle":"alice","name":"測試用戶 Alice","code":"KK-DEMO-A1","ownedPacks":[1]}}
```

錯誤只有 §1.2、§1.4 的共通錯誤。

## 5. 清單

所有清單端點都只看**自己的**清單：資料庫查詢條件一定帶 `user_id`，別人的清單 id 對你來說就是不存在（404，不透露「存在但不是你的」）。

路徑上的 `{id}` 必須符合 `^[A-Za-z0-9_-]{8,64}$`，否則 `400 清單 id 不正確`。

### GET /api/me/lists

登入：是。依最近修改（`updatedAt` 由新到舊）排序。

成功 `200`：

```json
{"lists":[{"id":"trip-demo01","name":"東京五天","type":"international","startDate":"2027-01-20","packs":[1,2],"checks":{"i:11":true,"i:12":true},"custom":[{"id":"cust-0001","name":"相機","bag":"carryon","categoryId":6}],"createdAt":1767000000000,"updatedAt":1767000000001}]}
```

沒有清單時 `{"lists":[]}`。

### GET /api/me/lists/{id}

登入：是。

成功 `200`：`{"list":<清單>}`（形狀見 §7.2）。

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 400 | `清單 id 不正確` | 路徑 id 格式不對 |
| 404 | `找不到這份清單` | 自己沒有這個 id（包含已刪除、別人的） |

### PUT /api/me/lists/{id}?base=<版本>

登入：是。建立或整份覆寫一份清單，以樂觀鎖防止兩台裝置互相蓋掉。流程見 §6。

query：

| 參數 | 必填 | 說明 |
|---|---|---|
| `base` | 是 | 用戶端手上那一份的版本（伺服器回過的 `updatedAt`）；新建帶 `0`。必須是 ≥ 0 的整數 |

body：一份清單（欄位與限制見 §7.2）。

伺服器寫入前的正規化：

- `name`、自訂物品名稱去頭尾空白。
- `packs` 去重（保留第一次出現的順序）；`custom` 沒給時存成 `[]`。
- `checks` 裡值為 `false` 的 key 丟掉。
- 更新時 `createdAt` 沿用伺服器上的值（用戶端改不了）；`updatedAt` 改成 `max(送來的 updatedAt, 目前版本 + 1)`，版本嚴格遞增。新建時兩者照送來的存。

成功：新建 `201`、更新 `200`，body 是伺服器存下的那一份：

```json
{"conflict":false,"list":{"id":"trip-demo01","name":"東京五天","type":"international","startDate":"2027-01-20","packs":[1,2],"checks":{"i:11":true,"i:12":true},"custom":[{"id":"cust-0001","name":"相機","bag":"carryon","categoryId":6}],"createdAt":1767000000000,"updatedAt":1767000000000}}
```

錯誤（依檢查順序，先遇到哪個就回哪個）：

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 400 | `清單 id 不正確` | 路徑 id 格式不對 |
| 429 | `操作太頻繁，請稍後再試` | 同一個帳號超過寫入限流（§1.6） |
| 400 | `base 版本不正確` | 沒帶 `base`、不是整數、小於 0，或大於 9999999999999 |
| 413 | `內容太大` | body 超過 64 KiB |
| 400 | `格式錯誤` | body 不是合法 JSON，或欄位型別不對 |
| 400 | §7.2 的驗證訊息 | 欄位不合規則（例如 `名稱不能空白`） |
| 400 | `清單 id 與網址不一致` | body 的 `id` 不等於路徑的 `{id}` |
| 400 | `專區不正確` | `packs` 有不存在的專區 id |
| 403 | `「滑雪專區」尚未開放` | `packs` 有 `coming_soon` 的專區（訊息帶專區名稱） |
| 403 | `還沒有「寵物專區」的使用權` | `packs` 有沒買的 `paid` 專區（訊息帶專區名稱） |
| 410 | `這份清單已經刪除`（帶 `"deleted":true`） | 這個 id 曾經被刪除過 |
| 409 | `這份清單已在其他裝置修改，請合併後再送出`（帶 `"conflict":true`、`"list"`） | 伺服器上的版本 ≠ `base`；或伺服器上沒有這份但 `base` ≠ 0（此時 `list` 是 `null`） |
| 400 | `自訂物品已達上限（每人 25 種）` | 寫入後自訂物品名稱種類超過額度（§7.3） |
| 400 | `清單最多 200 份` | 新建時已經有 200 份 |

409 範例（拿舊的 base 寫入）：

```json
{"conflict":true,"error":"這份清單已在其他裝置修改，請合併後再送出","list":{"id":"trip-demo01","name":"東京五天","type":"international","startDate":"2027-01-20","packs":[1,2],"checks":{"i:11":true,"i:12":true},"custom":[{"id":"cust-0001","name":"相機","bag":"carryon","categoryId":6}],"createdAt":1767000000000,"updatedAt":1767000000001}}
```

### DELETE /api/me/lists/{id}

登入：是。刪除清單並記一筆刪除紀錄（tombstone），同一個交易內完成。**冪等**：清單本來就不存在也成功，也一樣記刪除紀錄，之後這個 id 再也不能建立（PUT 回 410）。

成功 `200`：`{"ok":true}`

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 400 | `清單 id 不正確` | 路徑 id 格式不對 |
| 429 | `操作太頻繁，請稍後再試` | 同一個帳號超過寫入限流 |

刪除紀錄的理由：新建的清單 PUT 還在路上時就被刪除，遲到的 PUT 不能把它建回來（刪除為準）。

### GET /api/me/lists/{id}/progress

登入：是。依目前的公版清單與使用者**現在**的擁有權計算打包進度。

計算規則（`lists.ComputeProgress`）：

- 行李位置：國內 `domestic` 一個；國外固定 `carryon` 在前、`checked` 在後。
- 一個位置的物品 = 該位置的基本物品 + 清單加入而且使用者現在仍可使用的專區物品 + 該位置的自訂物品。清單裡有、但已經不能用的專區（例如退款）不算進分母。
- `percent` = `checked * 100 / total` 無條件捨去（避免 99.6% 顯示成 100% 但其實還沒完成）；`total` 為 0 時是 0。
- `complete`：每個位置都 `total > 0` 且全部勾完才是 `true`。

成功 `200`（國外、加入寵物與潛水專區、勾了護照與機票、自訂一個隨身的相機）：

```json
{"listId":"trip-demo01","bags":[{"bag":"carryon","checked":2,"total":8,"percent":25},{"bag":"checked","checked":0,"total":7,"percent":0}],"complete":false}
```

| 狀態碼 | 訊息 | 條件 |
|---|---|---|
| 400 | `清單 id 不正確` | 路徑 id 格式不對 |
| 404 | `找不到這份清單` | 自己沒有這個 id |

## 6. 版本與衝突流程

`updatedAt` 就是版本。用戶端每次 PUT 都帶上一次從伺服器拿到的版本當 `base`；整段「查刪除紀錄 → 讀目前版本 → 比對 → 檢查額度與份數 → 寫入」在同一個 SQLite `IMMEDIATE` 交易裡，比對與寫入之間不會被別的寫入插隊。10 個請求同時帶同一個 base 寫入，只會有 1 個成功、9 個 409（`TestConcurrentWritesSameBase`）。

```mermaid
flowchart TD
    A["PUT /api/me/lists/{id}?base=B"] --> V{"格式、專區權限<br/>驗證通過？"}
    V -- 否 --> E4["400 / 403 / 413"]
    V -- 是 --> T{"這個 id 有<br/>刪除紀錄？"}
    T -- 有 --> G["410 已刪除"]
    T -- 沒有 --> X{"伺服器上<br/>有這份？"}
    X -- 有 --> C{"目前版本 == B？"}
    C -- 否 --> K["409 + 伺服器那一份"]
    X -- 沒有 --> Z{"B == 0？"}
    Z -- 否 --> K0["409 + list: null"]
    Z -- 是 --> Q
    C -- 是 --> Q{"自訂物品額度<br/>與 200 份上限"}
    Q -- 超過 --> E5["400"]
    Q -- 通過 --> W["寫入<br/>版本 = max(送來的, 目前 + 1)"]
    W --> OK["201 新建 / 200 更新<br/>回傳新版本"]
```

用戶端收到 409 時的處理（正式產品的做法）：拿回應裡的 `list` 當伺服器版 S、上一次對齊的版本當基底 B、本機當 L，做三方合併後，以 S 的 `updatedAt` 當新的 `base` 再送一次。收到 410 表示另一台裝置刪了這份，以刪除為準。

## 7. 資料形狀

### 7.1 使用者 User

| 欄位 | 型別 | 說明 |
|---|---|---|
| `id` | int | 帳號 id |
| `handle` | string | 登入代號 |
| `name` | string | 顯示名稱 |
| `code` | string | 會員代號（客服對人用） |
| `ownedPacks` | int[] | 買過的專區 id（遞增排序；沒有時 `[]`） |

### 7.2 清單 List

| 欄位 | 型別 | 必填 | 限制與驗證訊息 |
|---|---|---|---|
| `id` | string | 是 | `^[A-Za-z0-9_-]{8,64}$`，否則 `清單 id 不正確` |
| `name` | string | 是 | 去頭尾空白後不可空（`名稱不能空白`），不可含控制字元（U+0000–U+001F、U+007F–U+009F）或雙向覆寫字元（U+202A–U+202E、U+2066–U+2069）（`名稱含有不允許的字元`），最多 40 個字元（`名稱最多 40 個字`，以字元計、不是 byte） |
| `type` | string | 是 | `domestic`（國內）或 `international`（國外），否則 `旅遊類型不正確` |
| `startDate` | string | 否 | 空字串，或 `YYYY-MM-DD`，否則 `出發日期格式不正確` |
| `createdAt` | int | 是 | 毫秒時間戳，必須 > 0 且 ≤ 9999999999999（約西元 2286 年；避免版本 +1 溢位，也讓 JS 讀得準），否則 `清單時間不正確` |
| `updatedAt` | int | 是 | 毫秒時間戳，範圍同 `createdAt`，否則 `清單時間不正確`；由伺服器決定最終值（§5 PUT） |
| `packs` | int[] | 否 | 最多 20 個（`專區太多`），每個 > 0（`專區不正確`）；權限檢查見 §5 PUT |
| `checks` | object | 否 | 最多 1000 個 key（`勾選項目太多`）；key 只能是 `i:<公版物品 id>` 或 `c:<自訂物品 id>`（`勾選項目不正確`）；值為 `false` 的 key 會被丟掉 |
| `custom` | object[] | 否 | 最多 300 個（`自訂物品最多 300 個`），每個見下表 |

`custom[]` 每一項（`name` 違規時回 `名稱不能空白`／`名稱含有不允許的字元`／`名稱最多 40 個字`，其餘回 `自訂物品內容不正確`）：

| 欄位 | 型別 | 限制 |
|---|---|---|
| `id` | string | 同清單 id 的格式；同一份清單內不可重複 |
| `name` | string | 去頭尾空白後 1–40 個字元，字元限制同清單名稱 |
| `bag` | string | 必須是這種旅行會用到的位置：國內只能 `domestic`；國外只能 `carryon` 或 `checked` |
| `categoryId` | int | > 0 |

驗證依上表由上到下進行，回第一個不合格的訊息。

### 7.3 自訂物品額度

- 每個人的自訂物品「名稱種類」上限 25 種，**跨所有清單合併計算**；名稱比對時去頭尾空白、轉小寫（`Camera` 與 `camera ` 算同一種），同名只算一次。
- 只擋「寫入後種類變多而且超過 25」：已經在用的名稱不耗額度；原本就超過的人（例如額度下修）刪東西時不會被擋。
- 單元測試：`golang/internal/lists/lists_test.go` 的 `TestCheckQuota`。

### 7.4 打包進度 Progress

| 欄位 | 型別 | 說明 |
|---|---|---|
| `listId` | string | 清單 id |
| `bags[]` | object[] | 每個行李位置一筆：`bag`、`checked`、`total`、`percent` |
| `complete` | bool | 所有位置都完成 |
