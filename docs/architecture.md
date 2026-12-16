# 架構

**結論**：正式產品是「Go 單一 binary＋SQLite＋內嵌靜態前端」的網站，App 是包住網站的 Flutter 外殼；多裝置同步靠伺服器樂觀鎖加前端三方合併。這個 repo 的展示版只取其中的後端核心（清單同步、付費規則、額度、進度），換掉需要第三方金鑰的部分，讓評審不用任何帳號就能跑起來。

> 展示版是從正式產品精選並改寫的核心，不是正式程式碼的完整複本。

**目錄**

- §1 正式產品架構
- §2 展示版架構與資料模型
- §3 展示版與正式版刻意的差異

## 1. 正式產品架構

### 1.1 全貌

```mermaid
flowchart LR
    subgraph Client["使用者端"]
        Web["瀏覽器<br/>（手機優先 RWD）"]
        App["iOS／Android App<br/>Flutter 外殼＋WebView"]
    end
    subgraph Server["Go 單一 binary"]
        Static["內嵌靜態前端<br/>HTML／CSS／JS 模組、PDF 字型"]
        API["JSON API<br/>登入、清單同步、專區、PDF"]
        DB[("SQLite<br/>WAL")]
    end
    subgraph Third["第三方"]
        OAuth["LINE／Google／Apple 登入"]
        Store["App Store／Google Play<br/>App 內購買"]
        Pay["網站金流"]
        Push["APNs／FCM 推播"]
    end
    Web --> Static
    Web --> API
    App -->|WebView 載入同一個網站| Static
    App -->|原生功能橋接| API
    API --> DB
    API --> OAuth
    API --> Store
    API --> Pay
    API --> Push
```

| 元件 | 做法 | 為什麼 |
|---|---|---|
| 後端 | Go 單一 binary，標準庫 `net/http`；靜態前端、PDF 字型用 `embed` 打包進 binary | 部署就是換一個檔案；一個人維運，沒有多服務的協調成本 |
| 資料庫 | SQLite（WAL、`IMMEDIATE` 交易拿寫入鎖）；報表用唯讀連線 | 單機流量足夠，備份就是複製檔案；寫入序列化讓樂觀鎖的「比對＋寫入」不會被插隊 |
| 前端 | 原生 JS 模組，沒有框架與建置步驟；手機優先 RWD | 首次載入小、改完 `go build` 就重新內嵌 |
| PDF | 伺服器產生（內嵌中文字型） | 各家手機瀏覽器列印行為不一致，伺服器產生才穩定 |
| App | Flutter 外殼＋WebView 載入正式網站，iOS 與 Android 同一份程式 | 功能只寫一次（在網站）；外殼只補 WebView 做不到、或商店規定要有的原生功能 |

### 1.2 登入

- 登入是**選用**的：訪客的清單存在瀏覽器 localStorage，登入後把訪客資料匯入帳號。
- 網站支援 LINE、Google、Apple 登入；一個帳號可以綁多種登入方式。不向登入服務要 email。
- 登入狀態是伺服器端 session（HttpOnly cookie），資料庫只存 session token 的雜湊。
- App 裡的登入不在 WebView 內進行（Google 不允許嵌入式 WebView 做 OAuth）：外殼走原生 SDK 或系統瀏覽器，完成後用一次性的交接流程把 session 帶回 WebView。
- App 內可以刪除帳號（商店規定），刪除前要輸入會員代號確認；用 Apple 登入的帳號會先撤銷 Apple 授權。

### 1.3 付費專區與購買

- 「專區」是可擴充的物品包（寵物、潛水、親子……），狀態分免費、付費、即將推出；另有一次買齊的方案。
- 網站走第三方金流；App 依商店規定走 App 內購買（Apple IAP／Google Play Billing）。**兩邊寫進同一張擁有權表**，在哪邊買的兩邊都能用。
- 購買以伺服器驗證為準：App 把交易憑證送到伺服器驗證後才入帳；退款由平台通知伺服器收回擁有權。
- 權限只在伺服器判斷，前端只負責顯示；沒擁有的專區，公版清單只給數量與預覽名稱。

### 1.4 多裝置同步

```mermaid
sequenceDiagram
    participant A as 裝置 A
    participant S as 伺服器
    participant B as 裝置 B
    A->>S: PUT 清單 base=v1
    S-->>A: 成功，版本 v2
    B->>S: PUT 清單 base=v1（B 還不知道 v2）
    S-->>B: 衝突，附上伺服器版 v2
    Note over B: 三方合併：基底 v1、本機、伺服器 v2
    B->>S: PUT 合併結果 base=v2
    S-->>B: 成功，版本 v3
```

- **樂觀鎖**：清單的 `updatedAt` 就是版本，每次寫入嚴格遞增。寫入帶 `base`（用戶端手上那一份的版本），伺服器上的版本不等於 `base` 就不寫入，回伺服器那一份。
- **前端三方合併**：基底 B（上次跟伺服器對齊時的樣子）、本機 L、伺服器 S。逐欄位合併：只有一邊改的取改的那邊，兩邊改到同一格取本機（後同步的那台）；集合類（勾選、專區、自訂物品）逐 key 合併，任何一邊刪掉的就是刪掉。合併後超過上限時不自動刪任何東西，交給使用者處理。
- **刪除為準**：刪除時同一個交易記一筆刪除紀錄，另一台遲到的寫入不能把清單建回來。

### 1.5 離線與退路

- **先本機、後同步**：每次修改先寫 localStorage 並記入待同步佇列，再去抖動後依序送出；失敗的（離線、逾時、5xx）留著重送，只有 4xx 才標成不再重送。
- **開站不等 API**：回訪者用本機快取的公版清單直接畫面；首次造訪有三層退路（API 逾時、模組載入看門狗、純 CSS 的「載入比較久？」提示），避免部署或網路抖動時停在白畫面。
- **App 離線可開**：只在 App 裡註冊 service worker，快取首頁殼與帶版本號的靜態檔；清單資料本來就在 localStorage，所以沒網路也看得到自己的清單。一般瀏覽器不註冊，行為不變。
- App 的原生功能另有：PDF 用系統分享面板、出發前本機通知（不需要推播伺服器）、公告推播。

## 2. 展示版架構與資料模型

### 2.1 元件

```mermaid
flowchart TD
    C["Postman／curl／瀏覽器"] -->|HTTP JSON| MW
    subgraph Binary["Go 單一 binary（golang/）"]
        MW["中介層（由外到內）<br/>panic 回收 → request id 與存取 log<br/>→ 安全標頭 → 同源檢查"]
        MW --> R["路由 net/http ServeMux<br/>找不到與方法不對也回 JSON"]
        R --> H["handlers<br/>登入驗證、限流、付費規則"]
        H --> L["internal/lists<br/>驗證、正規化、額度、進度<br/>（純邏輯，不碰 DB 與 HTTP）"]
        H --> S["internal/store<br/>參數化 SQL、樂觀鎖交易"]
    end
    S --> DB[("SQLite 檔案<br/>WAL、IMMEDIATE 交易")]
```

| 層 | 責任 | 不做什麼 |
|---|---|---|
| `internal/api` | HTTP：路由、中介層、登入驗證、限流、把錯誤轉成狀態碼與中文訊息 | 不寫 SQL |
| `internal/lists` | 純邏輯：清單驗證與正規化、自訂物品額度、進度計算 | 不碰 DB、不碰 HTTP，所以可以單獨做 table-driven 測試 |
| `internal/store` | 所有 SQL：schema、假資料、樂觀鎖交易、刪除紀錄 | 不知道 HTTP 狀態碼 |
| `cmd/server` | 讀環境變數、開 DB、寫入假資料、起伺服器、優雅關機 | — |

Python 版（`python` 分支）以 FastAPI 實作同一套 API 與同一份資料模型。

### 2.2 資料模型

```mermaid
erDiagram
    users ||--o{ sessions : "登入"
    users ||--o{ pack_owners : "擁有"
    packs ||--o{ pack_owners : "被擁有"
    packs |o--o{ categories : "專區分類"
    categories ||--o{ items : "包含"
    users ||--o{ lists : "建立"
    users ||--o{ list_tombstones : "刪除紀錄"

    users {
        INTEGER id PK
        TEXT handle UK "登入代號"
        TEXT name
        TEXT code UK "會員代號"
    }
    sessions {
        TEXT token_hash PK "SHA-256，不存原文"
        INTEGER user_id FK
        INTEGER expires_at "毫秒"
    }
    packs {
        INTEGER id PK
        TEXT slug UK
        TEXT name
        TEXT status "free / paid / coming_soon"
        INTEGER price_twd
        INTEGER sort
    }
    pack_owners {
        INTEGER user_id PK
        INTEGER pack_id PK
    }
    categories {
        INTEGER id PK
        TEXT bag "domestic / checked / carryon"
        TEXT name
        INTEGER pack_id FK "NULL 為基本分類"
        INTEGER sort
    }
    items {
        INTEGER id PK
        INTEGER category_id FK
        TEXT name
        INTEGER sort
    }
    lists {
        INTEGER user_id PK
        TEXT id PK "用戶端產生"
        TEXT data "整份清單 JSON"
        INTEGER updated_at "版本"
    }
    list_tombstones {
        INTEGER user_id PK
        TEXT id PK
        INTEGER deleted_at
    }
```

設計重點：

- **清單主鍵是 `(user_id, id)`**：id 由用戶端產生（離線時也能建立），不同人用到同一個 id 也不會撞；所有查詢都帶 `user_id`，越權在資料層就擋掉。
- **清單整份存成 JSON**：清單的形狀由前端擁有、欄位常常擴充；伺服器只需要驗證、比對版本與計算，不需要逐欄查詢。`updated_at` 另開一欄給排序與版本比對。
- **刪除紀錄另一張表**：刪除不是只刪列，還要擋住遲到的寫入（410）。
- **公版清單是資料，不是程式**：分類、物品、專區都在 DB，正式產品由後台改，不用重新部署。

## 3. 展示版與正式版刻意的差異

| 項目 | 正式產品 | 展示版 | 理由 |
|---|---|---|---|
| 登入 | LINE／Google／Apple OAuth | `POST /api/auth/dev-login`，用種子帳號代號換 token；`DEV_LOGIN=1` 才開 | 評審不需要第三方帳號與金鑰就能測 |
| 登入狀態 | HttpOnly cookie session | `Authorization: Bearer` token，24 小時 | Postman 好用；token 一樣只存雜湊 |
| 版本衝突回應 | 200 ＋ `"conflict":true`（配合既有前端） | 409 ＋ `"conflict":true` | 用標準狀態碼表達語意，評審一眼看得懂 |
| 清單欄位 | 另有隱藏、備註、自訂分類、完成時間、預覽專區等 | 只留 id、名稱、類型、日期、專區、勾選、自訂物品 | 只保留展示同步、權限、額度所需的欄位 |
| 自訂物品額度 | 訪客、會員、付費方案各不同 | 固定每人 25 種 | 規則（跨清單合併、同名不耗、只擋變多）相同 |
| 購買 | 網站金流＋App 內購買，伺服器驗證、退款收回 | 沒有購買流程，擁有權由假資料寫入（alice 擁有寵物專區） | 金流需要商家金鑰；展示重點是「伺服器端權限判斷」 |
| 其他功能 | PDF、購買清單、圖片附件、公告、推播、統計、後台 | 不包含 | 只保留後端核心 |
| 前端 | 內嵌靜態前端＋三方合併 | 只有 API（合併流程寫在 `docs/api.md` §6） | 前端合併是用戶端責任，展示版聚焦伺服器端 |
| 部署 | 正式主機、自動部署、監控 | `docker compose up` 或 `go run` | 評審在本機就能啟動 |
