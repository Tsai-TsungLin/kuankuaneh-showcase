# 款款欸（行李小助手）技術展示

**款款欸**是旅行行李清單：選國內或國外旅行，拿到分好行李位置（隨身、托運）的清單，邊收邊勾，多台裝置同步，不會漏帶東西。由 Lex 一人全端開發（後端、前端、App、部署）。

| 正式產品 | 連結 |
|---|---|
| 網站 | https://kuankuaneh.relexes.com |
| iOS App | https://apps.apple.com/tw/app/id6816712362 |
| Android App | https://play.google.com/store/apps/details?id=com.relexes.kuankuaneh |
| 展示影片 | [demo/demo.mp4](demo/demo.mp4)（4 分 31 秒，無口白、有字幕；各段時間碼見 [demo/README.md](demo/README.md)） |

> 這個 repo 是從正式產品精選並改寫的後端核心，不是正式程式碼的完整複本。正式產品的 OAuth 登入、金流、App 內購買、後台都不在這裡，展示版用假登入取代，評審不需要任何第三方帳號或金鑰就能啟動與測試。

## 30 秒導覽：從哪裡看起

| 想看 | 先看 |
|---|---|
| 跑起來、驗收 | 下方「啟動」→ [`golang/README.md`](golang/README.md) 的驗收步驟 |
| 用 Postman 打 API | [`postman/README.md`](postman/README.md)（40 個請求、91 個斷言，實測全綠） |
| 程式品質 | [`golang/README.md`](golang/README.md)「精選了哪些核心」：每條規則附檔案與行號 |
| 架構 | [`docs/architecture.md`](docs/architecture.md) |
| API 規格 | [`docs/api.md`](docs/api.md) |
| 資安 | [`docs/security.md`](docs/security.md)（8 項風險實測、金鑰與弱點掃描） |
| 產品與 AI 使用 | [`docs/README.md`](docs/README.md) 索引 |

## 架構

```mermaid
flowchart LR
    subgraph Prod["正式產品"]
        Web["網站<br/>（內嵌靜態前端）"]
        App["iOS／Android<br/>Flutter WebView 外殼"]
        Go["Go 單一 binary"]
        DB[("SQLite")]
        Web --> Go
        App --> Go
        Go --> DB
    end
    subgraph Demo["這個 repo（展示版）"]
        Client["Postman／curl"] --> API["API：清單同步、付費專區規則<br/>自訂物品額度、打包進度"]
        API --> SDB[("SQLite")]
    end
    Go -. 精選核心改寫 .-> API
```

展示版保留的核心：

- **多裝置同步的樂觀鎖**：版本不符回 409 附伺服器版，刪除為準（410），10 個併發寫入只成功 1 個。
- **付費專區權限只在伺服器判斷**：免費、付費（要買過）、即將推出三種狀態；沒買的只給預覽。
- **自訂物品額度**：每人 25 種、跨清單合併、同名不耗額度。
- **資安與異常處理**：越權 404、token 只存雜湊、同源檢查、限流、panic 回收、錯誤不外洩。

## 兩個分支

| 分支 | 內容 | 預設埠 |
|---|---|---|
| `master` | Go 版（`golang/`）與所有文件、Postman | 8080 |
| `python` | FastAPI 版（`python/`），API 與 Go 版完全一致 | 8000 |

切到 Python 版：`git checkout python`，說明見該分支的 `python/README.md`（master 上的 [`python/README.md`](python/README.md) 只是指引）。

**兩版一致的證據**：差異比對腳本（`python` 分支的 `python/scripts/diff_check.py`）對兩個服務送同一組請求，154 項 0 差異；同一份 Postman collection 兩邊都是 40 個請求、91 個斷言全綠。過程見 [`docs/ai-usage.md`](docs/ai-usage.md) §6。

## 啟動

**Docker（推薦，只需要 Docker）**：

```bash
docker compose up -d --build
curl http://localhost:8080/healthz      # {"status":"ok"}
docker compose down -v                  # 停止並刪掉資料
```

**go run（需要 Go 1.27）**：

```bash
cd golang
DEV_LOGIN=1 go run ./cmd/server         # :8080，資料庫 ./data/showcase.db
```

**Python 版**（先 `git checkout python`）：

```bash
# uv（需要 Python 3.12 以上）
cd python
uv sync && DEV_LOGIN=1 uv run python -m app.main   # :8000，資料庫 ./data/showcase.db
curl http://localhost:8000/healthz                 # {"status":"ok"}

# 或 Docker（在 repo 根目錄）
docker compose -f docker-compose.python.yml up -d --build
docker compose -f docker-compose.python.yml down -v
```

環境變數只有三個（`ADDR`、`DB_PATH`、`DEV_LOGIN`），見 [`.env.example`](.env.example)。

## 測試

```bash
cd golang
go build ./... && go vet ./... && go test -race ./...
golangci-lint run ./...
govulncheck ./...
```

API 整合測試 13 個（每個起真的 HTTP 伺服器＋獨立 SQLite）、純邏輯單元測試 2 組，涵蓋正常流程、越權、版本衝突、併發寫入、付費規則、輸入驗證、額度、跨站、限流、panic。實際結果見 [`golang/README.md`](golang/README.md#測試)。

## 假帳號

伺服器第一次啟動自動寫入，全部是虛構資料。用 `POST /api/auth/dev-login` 帶 `{"handle":"alice"}` 換 token。

| 帳號 | 狀態 |
|---|---|
| `alice` | 買過「寵物專區」（付費） |
| `bob` | 沒買任何專區（測付費規則與越權） |
| `carol` | 空帳號 |

專區：寵物（id 1，付費）、潛水（id 2，免費）、滑雪（id 3，即將推出）。

## 驗收步驟（摘要）

完整的 7 個正常步驟與 11 個異常步驟、預期與實際結果表在 [`golang/README.md`](golang/README.md#驗收步驟)。最快的方式是跑 Postman：

```bash
docker compose up -d --build
npx -y newman run postman/kuankuaneh.postman_collection.json   # 預期 40 個請求、91 個斷言、0 失敗
```

| 情境 | 預期 |
|---|---|
| alice 登入 → 建立清單 → 查進度 → 帶 base 更新 → 刪除 | 201 → 200（隨身 2/6 = 33%）→ 200（版本 +1）→ 200 |
| bob 把沒買的寵物專區加進清單 | 403 還沒有「寵物專區」的使用權 |
| bob 讀 alice 的清單 | 404 找不到這份清單 |
| 拿舊的 base 寫入 | 409 附伺服器那一份 |
| 刪除後再寫入 | 410 這份清單已經刪除 |
| 不帶 token、偽造 token | 401 |
| 跨站 Origin 寫入 | 403 不接受跨站請求 |

## Postman

匯入 `postman/kuankuaneh.postman_collection.json`，在 Collection 上按 Run。`baseUrl` 預設 `http://localhost:8080`（Go 版），改成 `http://localhost:8000` 就是打 Python 版。登入請求會把 token 存進 collection 變數，清單 id 每次隨機產生，可以重複跑。說明與實際執行結果見 [`postman/README.md`](postman/README.md)。

## 資料夾導覽

| 路徑 | 內容 |
|---|---|
| [`golang/`](golang/README.md) | Go 版 API：程式、測試、Dockerfile、說明與驗收 |
| [`python/`](python/README.md) | 指向 `python` 分支的 FastAPI 版 |
| [`postman/`](postman/README.md) | Postman collection 與執行結果 |
| [`docs/`](docs/README.md) | 產品提案、架構、API 規格、資安、AI 使用說明 |
| `docker-compose.yml` | 一行啟動 Go 版（:8080，假登入開啟，資料放 named volume） |
| `.env.example` | 環境變數說明 |
