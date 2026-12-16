# 資安

**結論**：9 項風險全部實測通過（curl 打本機服務＋自動化測試）；gitleaks（工作目錄與 git 歷史）沒有發現金鑰，govulncheck 沒有已知弱點；repo 不含金鑰、密碼、個資與內部主機資訊。

測試環境：Go 1.27.5、macOS arm64，服務以 `DEV_LOGIN=1 ADDR=:18080 go run ./cmd/server` 啟動（新的空資料庫）。以下 `$B` 是 `http://localhost:18080`，`$A`、`$BOB` 是 alice、bob 的 token。輸出是實際執行結果（token 已截掉）。

**目錄**

- §1 風險對照表
- §2 實測紀錄
- §3 金鑰與弱點掃描
- §4 repo 不含金鑰、密碼、個資的檢查
- §5 已知限制（刻意不修）

## 1. 風險對照表

| # | 風險 | 防護 | 驗證方式 | 實際結果 |
|---|---|---|---|---|
| 1 | 越權讀寫別人的清單（IDOR） | 清單主鍵是 `(user_id, id)`，所有 SQL 都帶登入者的 `user_id`；別人的 id 一律 404，不透露存在 | bob 用 alice 的清單 id 讀、讀進度、寫入；`TestCrossUserAccess` | 讀 404、進度 404、寫入落在 bob 自己的命名空間（409 `list:null`），alice 的清單不變（§2.1） |
| 2 | 未登入或偽造 token | 需要登入的端點一律檢查 `Bearer` token：雜湊後查表、檢查過期；登出刪除 session | 不帶 token、偽造 token、沒有 `Bearer ` 前綴、登出後再用；`TestUnauthenticated`、`TestHappyFlow` | 全部 401（§2.2） |
| 3 | 輸入驗證不足、超大 body | 路徑 id 白名單正規式；欄位型別、長度、格式、數量上限全部驗證；body 上限 64 KiB | 非 JSON、70 KiB body、各欄位違規；`TestBadInput` | 400／413，訊息為固定中文（§2.3） |
| 4 | CSRF／跨站請求 | token 放 `Authorization` 標頭（瀏覽器不自動帶）；寫入方法另擋 `Sec-Fetch-Site: cross-site` 與不同源的 `Origin` | 帶 `Origin: https://evil.example`、`Origin: null`、`Sec-Fetch-Site: cross-site` 送 DELETE；`TestCrossSiteBlocked` | 403 `不接受跨站請求`；GET 不受影響（§2.4） |
| 5 | SQL injection | 所有 SQL 都是參數化查詢（`?` 佔位），沒有字串拼接；id 另有白名單正規式 | handle 送 `' OR 1=1 --`、清單 id 送 `x' OR 1=1 --`、名稱送 `x'); DROP TABLE lists; --` | 登入 401、id 400；名稱被當成一般文字原樣存回，資料表完好（§2.5） |
| 6 | 暴力嘗試登入、灌寫入 | 登入依連線 IP 限流（每秒 1 次、連續 10 次）；寫入依帳號限流（每秒 5 次、連續 30 次）；不讀可偽造的 `X-Forwarded-For`；限流表有上限 | 連續 15 次登入、偽造 `X-Forwarded-For`；`TestLoginRateLimit` | 第 9 次起 429，換 `X-Forwarded-For` 照樣 429（§2.6） |
| 7 | 錯誤訊息外洩內部細節 | 可預期的錯誤回固定中文訊息；其他錯誤與 panic 一律 `500 系統忙碌，請稍後再試`，細節只寫 log（附 request id） | handler 故意 panic（`TestPanicRecovered`）；檢查所有錯誤回應 | 回 500 泛用訊息、不含 panic 內容；行程不中斷（§2.7） |
| 8 | token 外洩（DB 或 log） | DB 只存 token 的 SHA-256；存取 log 只記方法、路徑、狀態、耗時，不記 body 與標頭 | 直接查 SQLite、grep log | DB 查不到 token 原文、雜湊對得上；log 沒有 token（§2.8） |
| 9 | 名稱夾帶控制字元或雙向覆寫字元（弄亂畫面與 log、偽裝顯示順序） | 清單名稱與自訂物品名稱去頭尾空白後，含 U+0000–U+001F、U+007F–U+009F、U+202A–U+202E、U+2066–U+2069 一律拒絕 | 名稱送 NUL、RLO（U+202E）、自訂物品名稱送 BEL；`TestCleanName`、`TestNameDisallowedRunes` | 400 `名稱含有不允許的字元`；頭尾的換行照常被去掉、不算違規（§2.9） |

## 2. 實測紀錄

### 2.1 越權（IDOR）

alice 先建立清單 `trip-sqli01`，bob 用同一個 id 操作：

```console
$ curl -s -w ' %{http_code}\n' $B/api/me/lists/trip-sqli01 -H "Authorization: Bearer $BOB"
{"error":"找不到這份清單"}
 404
$ curl -s -w ' %{http_code}\n' $B/api/me/lists/trip-sqli01/progress -H "Authorization: Bearer $BOB"
{"error":"找不到這份清單"}
 404
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-sqli01?base=1" -H "Authorization: Bearer $BOB" \
    -d '{"id":"trip-sqli01","name":"hijack","type":"domestic","createdAt":1,"updatedAt":2}'
{"conflict":true,"error":"這份清單已在其他裝置修改，請合併後再送出","list":null}
 409
$ curl -s -w ' %{http_code}\n' $B/api/me/lists/trip-sqli01 -H "Authorization: Bearer $A" | cut -c1-80
{"list":{"id":"trip-sqli01","name":"x'); DROP TABLE lists; --","type":"domestic"
 200
```

bob 的寫入只會落在 bob 自己的 `(user_id, id)` 底下（`list:null` 表示 bob 自己沒有這份），alice 的清單內容沒變。

### 2.2 未登入與偽造 token

```console
$ curl -s -w ' %{http_code}\n' $B/api/me/lists
{"error":"請先登入"}
 401
$ FAKE=forged-token-123                                                  # 隨便編的 token
$ curl -s -w ' %{http_code}\n' $B/api/me/lists -H "Authorization: Bearer $FAKE"
{"error":"登入狀態已失效，請重新登入"}
 401
$ curl -s -w ' %{http_code}\n' $B/api/me/lists -H "Authorization: $A"        # 少了 Bearer 前綴
{"error":"請先登入"}
 401
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/logout -H "Authorization: Bearer $BOB"
{"ok":true}
 200
$ curl -s -w ' %{http_code}\n' $B/api/me -H "Authorization: Bearer $BOB"     # 登出後
{"error":"登入狀態已失效，請重新登入"}
 401
```

### 2.3 輸入驗證與 body 上限

```console
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -d 'nope'
{"error":"格式錯誤"}
 400
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -d '{"handle":""}'
{"error":"帳號代號不正確"}
 400
$ python3 -c "import json;print(json.dumps({'id':'trip-big001','name':'a'*(70*1024),'type':'domestic','createdAt':1,'updatedAt':1}))" > big.json
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-big001?base=0" -H "Authorization: Bearer $A" --data-binary @big.json
{"error":"內容太大"}
 413
```

欄位逐一違規（名稱空白、超過 40 字、類型錯、日期格式錯、時間 0、勾選 key 格式錯、自訂物品放錯行李位置、缺 base、base 為負、id 格式錯、id 與網址不一致）由 `TestBadInput` 涵蓋：

```console
$ go test -count=1 -run 'TestBadInput' -v ./internal/api/
--- PASS: TestBadInput (0.01s)
```

### 2.4 CSRF／跨站

```console
$ curl -s -w ' %{http_code}\n' -XDELETE $B/api/me/lists/trip-sqli01 -H "Authorization: Bearer $A" -H 'Origin: https://evil.example'
{"error":"不接受跨站請求"}
 403
$ curl -s -w ' %{http_code}\n' -XDELETE $B/api/me/lists/trip-sqli01 -H "Authorization: Bearer $A" -H 'Sec-Fetch-Site: cross-site'
{"error":"不接受跨站請求"}
 403
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -H 'Origin: null' -d '{"handle":"carol"}'
{"error":"不接受跨站請求"}
 403
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -H 'Origin: http://localhost:18080' -d '{"handle":"carol"}' | cut -c1-40
{"expiresAt":1797490132078,"token":"Glva
 200
$ curl -s -w ' %{http_code}\n' $B/api/me/lists -H "Authorization: Bearer $A" -H 'Origin: https://evil.example' | cut -c1-40
{"lists":[{"id":"trip-sqli01","name":"x'
 200
```

同源的 `Origin` 放行；GET 不檢查（讀取不改狀態，而且沒有 token 也讀不到私人資料）。

### 2.5 SQL injection

```console
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -d "{\"handle\":\"' OR 1=1 --\"}"
{"error":"帳號不存在"}
 401
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -d "{\"handle\":\"alice' --\"}"
{"error":"帳號不存在"}
 401
$ curl -s -w ' %{http_code}\n' "$B/api/me/lists/x'%20OR%201=1%20--" -H "Authorization: Bearer $A"
{"error":"清單 id 不正確"}
 400
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-sqli01?base=0" -H "Authorization: Bearer $A" \
    -d "{\"id\":\"trip-sqli01' OR 1=1 --\",\"name\":\"x\",\"type\":\"domestic\",\"createdAt\":1,\"updatedAt\":1}"
{"error":"清單 id 不正確"}
 400
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-sqli01?base=0" -H "Authorization: Bearer $A" \
    -d "{\"id\":\"trip-sqli01\",\"name\":\"x'); DROP TABLE lists; --\",\"type\":\"domestic\",\"createdAt\":1,\"updatedAt\":1}"
{"conflict":false,"list":{"id":"trip-sqli01","name":"x'); DROP TABLE lists; --","type":"domestic","startDate":"","packs":[],"checks":{},"custom":[],"createdAt":1,"updatedAt":1}}
 201
$ curl -s -w ' %{http_code}\n' "$B/api/me/lists" -H "Authorization: Bearer $A" | cut -c1-200
{"lists":[{"id":"trip-sqli01","name":"x'); DROP TABLE lists; --","type":"domestic","startDate":"","packs":[],"checks":{},"custom":[],"createdAt":1,"updatedAt":1}]}
 200
```

`' OR 1=1 --` 被當成一個不存在的帳號代號；`DROP TABLE` 被當成清單名稱原樣存回，`lists` 表照常可查。程式碼面：`golang/internal/store/store.go` 的每一句 SQL 都用 `?` 參數，全檔沒有 `fmt.Sprintf` 或字串相加組 SQL。

### 2.6 暴力嘗試限流

```console
$ for i in $(seq 1 15); do curl -s -o /dev/null -w '%{http_code} ' -XPOST $B/api/auth/dev-login -d '{"handle":"carol"}'; done
200 200 200 200 200 200 200 200 429 429 429 429 429 429 429
$ curl -s -XPOST $B/api/auth/dev-login -d '{"handle":"carol"}'
{"error":"嘗試太頻繁，請稍後再試"}
$ curl -s -w ' %{http_code}\n' -XPOST $B/api/auth/dev-login -H 'X-Forwarded-For: 1.2.3.4' -d '{"handle":"carol"}'
{"error":"嘗試太頻繁，請稍後再試"}
 429
```

連續上限是 10 次，這裡第 9 次就 429 是因為同一個 IP 在前面的測試已經用掉額度。偽造 `X-Forwarded-For` 換不到新的額度。

### 2.7 錯誤訊息不外洩

`TestPanicRecovered`（`golang/internal/api/api_test.go`）讓 handler `panic("boom")`，斷言回應是 500、含「系統忙碌」、**不含** `boom`：

```console
$ go test -count=1 -run 'TestPanicRecovered' -v ./internal/api/
--- PASS: TestPanicRecovered (0.00s)
PASS
```

其他內部錯誤（資料庫失敗等）都走 `fail()` 的 default 分支：回 `500 {"error":"系統忙碌，請稍後再試"}`，錯誤細節與 request id 只寫進 log。本文件與 [`api.md`](api.md) 列出的所有錯誤訊息都是固定中文字串，不含 SQL、路徑或堆疊。

### 2.8 token 只存雜湊、不進 log

```console
$ sqlite3 showcase.db "SELECT substr(token_hash,1,16)||'…', length(token_hash), user_id FROM sessions LIMIT 3;"
fec4526b9688b761…|64|1
27cd06887f559481…|64|1
1fd4ea5fb62445eb…|64|3
$ sqlite3 showcase.db "SELECT COUNT(*) FROM sessions WHERE token_hash = '$A';"          # 用 token 原文查
0
$ printf %s "$A" | shasum -a 256 | cut -c1-16                                           # 自己算雜湊
fec4526b9688b761
$ grep -cE '"token"|Bearer|Authorization' server.log                                    # 跑完整份 Postman 後的存取 log
0
```

token 是 32 bytes 的 `crypto/rand` 隨機值；DB 外洩也拿不到可用的 token。

### 2.9 名稱裡的控制字元與雙向覆寫字元

服務以 `DEV_LOGIN=1 ADDR=:18081 go run ./cmd/server` 啟動（新的空資料庫），`$B` 是 `http://localhost:18081`。body 裡的 `\u0000`、`\u202e`、`\u0007`、`\n` 是 JSON 跳脫，伺服器解析後才是實際字元：

```console
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-ctrl01?base=0" -H "Authorization: Bearer $A" \
    -d '{"id":"trip-ctrl01","name":"東京\u0000五天","type":"domestic","createdAt":1,"updatedAt":1}'
{"error":"名稱含有不允許的字元"}
 400
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-ctrl01?base=0" -H "Authorization: Bearer $A" \
    -d '{"id":"trip-ctrl01","name":"invoice\u202etxt.exe","type":"domestic","createdAt":1,"updatedAt":1}'
{"error":"名稱含有不允許的字元"}
 400
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-ctrl01?base=0" -H "Authorization: Bearer $A" \
    -d '{"id":"trip-ctrl01","name":"東京","type":"domestic","createdAt":1,"updatedAt":1,"custom":[{"id":"cust-0001","name":"相\u0007機","bag":"domestic","categoryId":1}]}'
{"error":"名稱含有不允許的字元"}
 400
$ curl -s -w ' %{http_code}\n' -XPUT "$B/api/me/lists/trip-ctrl01?base=0" -H "Authorization: Bearer $A" \
    -d '{"id":"trip-ctrl01","name":"東京","type":"domestic","createdAt":1,"updatedAt":1,"custom":[{"id":"cust-0001","name":"相機\n","bag":"domestic","categoryId":1}]}'
{"conflict":false,"list":{"id":"trip-ctrl01","name":"東京","type":"domestic","startDate":"","packs":[],"checks":{},"custom":[{"id":"cust-0001","name":"相機","bag":"domestic","categoryId":1}],"createdAt":1,"updatedAt":1}}
 201
```

前三筆被擋、資料庫沒有寫入；第四筆的換行在頭尾，去空白時就被拿掉，名稱存成「相機」。邊界值（U+001F／U+0080／U+009F／U+2069 擋下，U+00A0／U+202F／U+2065 放行）與「控制字元的檢查先於字數檢查」由 `TestCleanName` 涵蓋，清單名稱與自訂物品名稱兩條 API 路徑由 `TestNameDisallowedRunes` 涵蓋。

## 3. 金鑰與弱點掃描

```console
$ gitleaks version
8.30.1
$ gitleaks dir . --redact          # 排除本機工作目錄 .claude/（不進 git，評審 clone 下來沒有這個目錄）
INF scanned ~199823 bytes (199.82 KB) in 23.6ms
INF no leaks found
$ gitleaks git . --redact          # 所有分支的 git 歷史
INF 21 commits scanned.
INF scanned ~423444 bytes (423.44 KB) in 130ms
INF no leaks found
$ cd golang && govulncheck ./...
No vulnerabilities found.
$ govulncheck -version
Go: go1.27.5
Scanner: govulncheck@v1.9.0
DB: https://vuln.go.dev
DB updated: 2026-12-11 21:51:05 +0000 UTC
```

公開前已整理 git 歷史：開發過程中曾貼進文件的本機假 token 不在任何 commit 裡，`gitleaks git` 對全部歷史回 no leaks found。


靜態檢查：`golangci-lint run ./...`（啟用 gosec、errorlint、bodyclose 等，設定在 `golang/.golangci.yml`）結果 `0 issues.`。

## 4. repo 不含金鑰、密碼、個資的檢查

| 檢查 | 指令（對 `git ls-files` 的所有檔案） | 結果 |
|---|---|---|
| 金鑰 | `gitleaks dir`、`gitleaks git`（§3） | 沒有發現 |
| email | `grep -nIE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'` | 0 筆 |
| IP 位址 | `grep -nIE '\b([0-9]{1,3}\.){3}[0-9]{1,3}\b'`（排除 `127.0.0.1`、`0.0.0.0` 與文件裡的範例 `1.2.3.4`） | 0 筆 |
| 密碼、私鑰字樣 | `grep -nIiE 'password\|passwd\|secret\|api[_-]?key\|private[_-]?key\|BEGIN (RSA\|EC\|OPENSSH)'` | 只命中本文件這一列的檢查指令本身，不是金鑰 |
| 台灣手機號碼 | `grep -nIE '09[0-9]{2}-?[0-9]{3}-?[0-9]{3}'` | 0 筆 |
| `.env` 是否進 git | `.gitignore` 排除 `.env`，只提交 `.env.example`（只有 `ADDR`、`DB_PATH`、`DEV_LOGIN`，沒有任何金鑰） | 確認 |

假資料（`golang/internal/store/seed.go`）全部是虛構的：帳號 `alice`／`bob`／`carol`、顯示名稱「測試用戶 …」、會員代號 `KK-DEMO-…`，沒有真實使用者資料。正式產品的 OAuth、金流、App 內購買、推播的金鑰只存在正式環境的伺服器上，從未進入這個 repo。

## 5. 已知限制（刻意不修）

**結論**：以下六項在展示版刻意不修。第 1–3 項只影響「已登入的同一個帳號」自己的資源，受寫入限流與清單數量上限約束；第 4 項是部署環境造成的限流誤差；第 5 項只有刻意送上限值的人會碰到；第 6 項只影響回應格式、不外洩內部資訊。正式產品的做法寫在最後一欄。

| # | 限制 | 影響範圍 | 正式產品會怎麼做 |
|---|---|---|---|
| 1 | 每個帳號的刪除紀錄（`list_tombstones`）沒有上限，只受寫入限流擋（每秒 5 次、連續 30 次） | 一個帳號可以靠「建立→刪除」反覆累積刪除紀錄，讓資料庫慢慢變大；不影響其他帳號的資料或權限 | 刪除紀錄設保留期限或每人上限，由背景工作定期清掉過期的 |
| 2 | 過期的 session 不會清除 | 過期的 session 驗證時一律視為無效（查詢條件帶 `expires_at`），不會被拿來登入；只是資料表會留著這些列。表裡只有 token 的雜湊，沒有原文 | 背景工作定期刪除過期 session，或登入時順手清掉同一帳號的過期 session |
| 3 | 每次 PUT 都會讀出這個人的所有清單來算自訂物品額度（最多 200 份 × 64 KiB） | 單次寫入最壞要讀約 12.5 MiB 並解析；只有帳號本人的寫入會觸發，受寫入限流約束 | 額度另存一份彙總（寫入時增減），PUT 只讀彙總，不讀全部清單 |
| 4 | 登入限流以連線來源 IP 為 key。在 Docker Desktop 經過埠轉發時，容器看到的來源 IP 都是 gateway；IPv6 則是每個位址各算一份 | Docker Desktop 上所有人共用同一份登入額度，一個人用完其他人也會 429；IPv6 用戶換一個位址就有新額度 | 部署在能看到真實來源 IP 的位置（或只信任自家反向代理給的來源）；IPv6 以 /64 當 key |
| 5 | 版本號耗盡：清單用上限值 9999999999999 建立後，下一次更新的版本會變成上限 +1，超過上限；之後帶這個版本當 `base` 會被拒絕（`base 版本不正確`），帶舊版本則是 409，這份清單從此無法再更新 | 只有刻意送上限值的人會碰到，影響的是他自己那份清單 | 改用伺服器產生的獨立版本序號，不拿用戶端送來的時間戳當版本 |
| 6 | 只有格式壞掉的 HTTP 請求（例如請求列或標頭無法解析），會由 Go 的 `net/http` 在進到 handler 之前直接回純文字 400，不是 `{"error":…}` | 只影響回應格式，內容是框架的固定文字，不含內部資訊；格式正確的請求一律是 JSON 錯誤 | 前面放反向代理統一錯誤頁，或接受這個框架行為 |
