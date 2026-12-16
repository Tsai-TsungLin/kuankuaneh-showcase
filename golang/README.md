# Golang 版

款款欸的後端核心：行李清單的建立、同步（樂觀鎖）、付費專區權限、自訂物品額度與打包進度。單一 binary（Go 標準庫 `net/http` + 純 Go SQLite），不需要任何外部服務或金鑰。

> 展示版是從正式產品精選並改寫的核心，不是正式程式碼的完整複本。正式產品的 OAuth 登入、金流、App 內購買、後台、統計都不在這裡；差異見 [`../docs/architecture.md`](../docs/architecture.md) §3。

## 精選了哪些核心

### 業務規則

| 規則 | 位置 | 測試 |
|---|---|---|
| 付費專區只有一個判斷點：免費人人可用、付費要買過、即將推出誰都不能用 | [`internal/api/handlers.go#L141`](internal/api/handlers.go#L141)（`usable`） | `TestPackRules` |
| 公版清單依擁有權過濾：沒買的專區只給數量與 5 個名稱的預覽 | [`internal/api/handlers.go#L148`](internal/api/handlers.go#L148)（`catalog`） | `TestPackRules` |
| 寫入清單時檢查專區權限（不存在 400、即將推出或沒買 403） | [`internal/api/handlers.go#L310`](internal/api/handlers.go#L310)（`checkPacks`） | `TestPackRules` |
| 樂觀鎖：base 不符回 409 附伺服器版；版本嚴格遞增；整段在 IMMEDIATE 交易內 | [`internal/store/store.go#L345`](internal/store/store.go#L345)（`PutList`） | `TestVersionConflict`、`TestConcurrentWritesSameBase` |
| 刪除為準：刪除紀錄讓遲到的寫入建不回來（410），刪除冪等 | [`internal/store/store.go#L458`](internal/store/store.go#L458)（`DeleteList`） | `TestHappyFlow` |
| 自訂物品額度：每人 25 種、跨清單合併、同名不耗額度、只擋「變多」 | [`internal/lists/lists.go#L193`](internal/lists/lists.go#L193)（`CheckQuota`） | `TestCheckQuota`、`TestCustomQuota` |
| 打包進度：退款後不能用的專區不算分母、國外兩個位置都完成才算完成、百分比無條件捨去 | [`internal/lists/progress.go#L27`](internal/lists/progress.go#L27)（`ComputeProgress`） | `TestComputeProgress`、`TestHappyFlow` |
| 輸入驗證與正規化（id、名稱字數、類型、日期、勾選 key 格式、各種上限） | [`internal/lists/lists.go#L108`](internal/lists/lists.go#L108)（`Normalize`） | `TestBadInput` |

### 資安

| 防護 | 位置 | 測試 |
|---|---|---|
| 越權：所有清單查詢都帶 `user_id`，別人的 id 一律 404 | [`internal/store/store.go#L314`](internal/store/store.go#L314)（`List`）、[`internal/api/handlers.go#L242`](internal/api/handlers.go#L242) | `TestCrossUserAccess` |
| token 只存 SHA-256 雜湊 | [`internal/store/store.go#L112`](internal/store/store.go#L112)（`HashToken`） | 見 [`../docs/security.md`](../docs/security.md) |
| 登入驗證：沒帶 401、無效或過期 401 | [`internal/api/handlers.go#L27`](internal/api/handlers.go#L27)（`auth`） | `TestUnauthenticated` |
| 同源檢查擋跨站寫入（CSRF 第二道防線） | [`internal/api/server.go#L179`](internal/api/server.go#L179)（`sameOrigin`） | `TestCrossSiteBlocked` |
| 限流：登入依 IP、寫入依帳號；不讀可偽造的 `X-Forwarded-For`；限流表有上限 | [`internal/api/server.go#L202`](internal/api/server.go#L202)（`allow`）、[`#L236`](internal/api/server.go#L236)（`clientIP`） | `TestLoginRateLimit` |
| 參數化查詢，沒有任何字串拼接 SQL | [`internal/store/store.go`](internal/store/store.go) 全檔 | 見 [`../docs/security.md`](../docs/security.md) |
| body 上限 64 KiB、安全標頭、`Cache-Control: no-store` | [`internal/api/server.go#L262`](internal/api/server.go#L262)（`readJSON`）、[`#L169`](internal/api/server.go#L169) | `TestBadInput` |

### 異常處理

| 處理 | 位置 | 測試 |
|---|---|---|
| 錯誤分類：可預期的錯誤回對應狀態碼與中文訊息，其他一律 500 泛用訊息、細節只寫 log | [`internal/api/server.go#L277`](internal/api/server.go#L277)（`fail`） | `TestBadInput`、`TestVersionConflict` |
| panic 回收：寫 log（含 stack）、回 500，行程不中斷 | [`internal/api/server.go#L153`](internal/api/server.go#L153)（`recoverPanic`） | `TestPanicRecovered` |
| 404／405 也回 JSON 錯誤格式 | [`internal/api/server.go#L81`](internal/api/server.go#L81)（`jsonFallback`） | `TestRoutingErrorsAreJSON` |
| request id：每個回應帶 `X-Request-Id`，同一個值寫進存取 log；log 不記 body、不記 token | [`internal/api/server.go#L138`](internal/api/server.go#L138)（`accessLog`） | — |
| 優雅關機：收到 SIGTERM 停收新連線，給進行中的請求 5 秒收尾 | [`cmd/server/main.go#L77`](cmd/server/main.go#L77) | — |

## 目錄

| 路徑 | 內容 |
|---|---|
| `cmd/server/` | 進入點：讀環境變數、開 DB、寫入假資料、起 HTTP 伺服器 |
| `internal/api/` | HTTP 層：路由、中介層（panic 回收、request id、安全標頭、同源檢查）、限流、錯誤回應 |
| `internal/lists/` | 純邏輯：清單驗證與正規化、額度、進度計算（不碰 DB 與 HTTP，單獨可測） |
| `internal/store/` | SQLite 資料層：schema、假資料、所有 SQL |

## 環境需求

- Go 1.27 以上（`go.mod` 宣告 `go 1.27`），或 Docker。
- 不需要 cgo（SQLite driver 是純 Go 的 `modernc.org/sqlite`）。

## 啟動

**go run**（在這個目錄）：

```bash
DEV_LOGIN=1 go run ./cmd/server
# 監聽 :8080，資料庫 ./data/showcase.db（第一次啟動自動寫入假資料）
curl http://localhost:8080/healthz   # {"status":"ok"}
```

**Docker**（在 repo 根目錄）：

```bash
docker compose up -d --build
curl http://localhost:8080/healthz
docker compose down -v               # 停止並刪掉資料
```

環境變數：`ADDR`（預設 `:8080`）、`DB_PATH`（預設 `./data/showcase.db`）、`DEV_LOGIN`（`1` 才開放假登入）。說明見根目錄 [`.env.example`](../.env.example)。

## 測試

```bash
go build ./... && go vet ./... && go test -race ./...
golangci-lint run ./...     # 設定在 .golangci.yml（gosec、errorlint、bodyclose 等）
govulncheck ./...
```

實際結果（Go 1.27.5、macOS arm64）：

```
ok  	github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/api	1.374s
ok  	github.com/Tsai-TsungLin/kuankuaneh-showcase/golang/internal/lists	1.362s
```

`golangci-lint run ./...`：`0 issues.`；`govulncheck ./...`：`No vulnerabilities found.`

測試清單：API 整合測試 13 個（`internal/api/api_test.go`，每個測試起一個真的 HTTP 伺服器＋自己的 SQLite 檔，可並行）、純邏輯單元測試 2 組（`internal/lists/lists_test.go`）。

## 假帳號

第一次啟動時寫入（[`internal/store/seed.go`](internal/store/seed.go)），全部是虛構資料。

| 帳號代號 | 狀態 | 用來測 |
|---|---|---|
| `alice` | 買過「寵物專區」（付費 NT$149） | 正常流程、付費專區可用 |
| `bob` | 沒買任何專區 | 付費規則 403、越權讀 alice 的清單 |
| `carol` | 空帳號 | 自訂物品額度 |

專區：寵物（`id 1`，付費）、潛水（`id 2`，免費）、滑雪（`id 3`，即將推出）。

登入：

```bash
curl -s -XPOST localhost:8080/api/auth/dev-login -d '{"handle":"alice"}'
# {"expiresAt":...,"token":"<token>","user":{"id":1,"handle":"alice",...,"ownedPacks":[1]}}
```

## 驗收步驟

先 `DEV_LOGIN=1 go run ./cmd/server`，以下用 `$A`、`$B` 代表 alice、bob 的 token，`$ID` 代表一個新的清單 id（例如 `trip-0001abc`），`$NOW` 代表毫秒時間戳。清單 body：

```json
{"id":"$ID","name":"東京五天","type":"international","packs":[1],
 "checks":{"i:11":true,"i:12":true},
 "custom":[{"id":"cust-0001","name":"相機","bag":"carryon","categoryId":6}],
 "createdAt":$NOW,"updatedAt":$NOW}
```

「實際結果」是用 curl 對 `DEV_LOGIN=1 go run ./cmd/server` 逐步打出來的回應（狀態碼＋body 節錄）。更完整的自動化版本是 Postman collection（[`../postman/`](../postman/README.md)，40 個請求、91 個斷言全綠）。

### 正常流程

| # | 步驟 | 預期結果 | 實際結果 |
|---|---|---|---|
| N1 | `GET /healthz` | 200 `{"status":"ok"}` | 200 `{"status":"ok"}` |
| N2 | `POST /api/auth/dev-login` `{"handle":"alice"}` | 200，拿到 token 與 `ownedPacks:[1]` | 200 `{"expiresAt":1797490521112,"token":"h3bJ…","user":{"id":1,"handle":"alice",…` |
| N3 | `GET /api/catalog`（帶 `$A`） | 200，24 個物品；寵物、潛水可用，滑雪不可用 | 200，`items=24`，`usable=[true, true, false]` |
| N4 | `PUT /api/me/lists/$ID?base=0`（`$A`） | 201 新建 | 201 `{"conflict":false,"list":{"id":"trip-1797404121","name":"東京五天",…` |
| N5 | `GET /api/me/lists/$ID/progress`（`$A`） | 200，隨身 2/6 = 33% | 200 `{"bags":[{"bag":"carryon","checked":2,"total":6,"percent":33},…` |
| N6 | `PUT …?base=$NOW`（`$A`，帶目前版本） | 200，版本 +1 | 200 `{"conflict":false,"list":{…` |
| N7 | `DELETE /api/me/lists/$ID`（`$A`） | 200 `{"ok":true}` | 200 `{"ok":true}` |

### 異常流程

| # | 步驟 | 預期結果 | 實際結果 |
|---|---|---|---|
| E1 | bob 建立清單，`packs:[1]`（沒買的寵物專區） | 403 還沒有「寵物專區」的使用權 | 403 `{"error":"還沒有「寵物專區」的使用權"}` |
| E2 | bob 建立清單，`packs:[3]`（即將推出） | 403 「滑雪專區」尚未開放 | 403 `{"error":"「滑雪專區」尚未開放"}` |
| E3 | bob `GET /api/me/lists/$ID`（alice 的清單） | 404，不透露存在 | 404 `{"error":"找不到這份清單"}` |
| E4 | `GET /api/me/lists` 不帶 token | 401 請先登入 | 401 `{"error":"請先登入"}` |
| E5 | `GET /api/me/lists` 帶偽造 token | 401 登入狀態已失效 | 401 `{"error":"登入狀態已失效，請重新登入"}` |
| E6 | N6 之後再用同一個舊 base PUT | 409，附伺服器那一份 | 409 `{"conflict":true,"error":"這份清單已在其他裝置修改，請合併後再送出","list":{…` |
| E7 | N7 刪除後再 `PUT …?base=0` | 410 已刪除 | 410 `{"deleted":true,"error":"這份清單已經刪除"}` |
| E8 | PUT body `{not json` | 400 格式錯誤 | 400 `{"error":"格式錯誤"}` |
| E9 | PUT body 70 KiB | 413 內容太大 | 413 `{"error":"內容太大"}` |
| E10 | DELETE 帶 `Origin: https://evil.example` | 403 不接受跨站請求 | 403 `{"error":"不接受跨站請求"}` |
| E11 | 連續 12 次 dev-login | 前幾次 200，之後 429 | `200 200 200 200 200 200 200 429 429 429 429 429`（前面步驟已用掉 3 次額度，連續上限 10） |

完整的 API 規格（每個端點的輸入、限制、所有錯誤訊息）見 [`../docs/api.md`](../docs/api.md)。
