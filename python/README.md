# Python 版

款款欸展示版 API 的 Python（FastAPI）實作。規格來源是 Go 版（master 分支的 `golang/`），對照文件是 [`../docs/api.md`](../docs/api.md)：端點、狀態碼、JSON 形狀、錯誤訊息（逐字）、版本與刪除紀錄規則、自訂物品額度、付費專區規則、限流、同源檢查、413、404／405 的 JSON 錯誤、500 泛用訊息、回應標頭、`DEV_LOGIN`、session 只存 SHA-256，全部和 Go 版一致。FastAPI 預設的 `{"detail": ...}` 與 422 不會出現，`/docs`、`/openapi.json` 也關掉了（回 404 JSON，同 Go 版）。

## 目錄

| 路徑 | 對應 Go 版 | 內容 |
|---|---|---|
| `app/main.py` | `cmd/server` | 讀環境變數、開 DB、寫入假資料、起 uvicorn |
| `app/api/` | `internal/api` | 中介層（panic 回收、request id、安全標頭、同源檢查、路徑清理）、路由、限流、錯誤回應 |
| `app/domain/` | `internal/lists` | 純邏輯：清單驗證與正規化、額度、進度計算 |
| `app/store/` | `internal/store` | SQLite 資料層：schema、假資料、所有 SQL（參數化） |
| `app/gojson.py` | `encoding/json` | 照 Go `json.Decoder`／`json.Encoder` 的行為解析 body 與輸出回應 |
| `tests/` | `*_test.go` | pytest，移植 Go 的 `api_test.go` 與 `lists_test.go` |
| `scripts/diff_check.py` | — | 對 Go 與 Python 兩個服務送同一組請求，逐位元組比對 |

## 環境需求

- Python 3.12 以上（`.python-version` 是 3.14，Docker 映像也是 3.14）
- [uv](https://docs.astral.sh/uv/)
- 或 Docker

## 啟動

**uv**（在這個目錄）：

```bash
uv sync
DEV_LOGIN=1 uv run python -m app.main
# 監聽 :8000，資料庫 ./data/showcase.db（第一次啟動自動寫入假資料）
curl http://localhost:8000/healthz   # {"status":"ok"}
```

**Docker**（在 repo 根目錄）：

```bash
docker compose -f docker-compose.python.yml up -d --build
curl http://localhost:8000/healthz
docker compose -f docker-compose.python.yml down -v   # 停止並刪掉資料
```

只用 Dockerfile：`docker build -t kuankuaneh-python python && docker run --rm -p 127.0.0.1:8000:8000 -e DEV_LOGIN=1 kuankuaneh-python`。

環境變數和 Go 版相同：`ADDR`（預設 `:8000`）、`DB_PATH`（預設 `./data/showcase.db`）、`DEV_LOGIN`（`1` 才開放假登入）。

## 假帳號

第一次啟動時寫入（`app/store/seed.py`），全部是虛構資料，和 Go 版相同。

| 帳號代號 | 狀態 | 用來測 |
|---|---|---|
| `alice` | 買過「寵物專區」（付費） | 正常流程、付費專區可用 |
| `bob` | 沒買任何專區 | 付費規則 403、越權讀 alice 的清單 |
| `carol` | 空帳號 | 自訂物品額度 |

```bash
curl -s -XPOST localhost:8000/api/auth/dev-login -d '{"handle":"alice"}'
```

## 測試

```bash
uv run pytest -q
```

`tests/test_api.py` 每個測試起一個真的 uvicorn 伺服器＋自己的 SQLite 檔，對應 Go 的 13 個 API 整合測試（含 10 個請求帶同一個 base 同時寫入、只能 1 個成功），另加回應標頭、「session 只存 token 的 SHA-256」、偽造 `X-Forwarded-For` 拿不到新的限流額度、登入在讀 body 之前就回 404／429、深層巢狀 JSON；`tests/test_lists.py` 對應 `lists_test.go`（額度、進度），另加 JSON 解析、body 上限、輸出跳脫、日期格式與 Go 的比對；`tests/test_store.py` 驗證 `COMMIT` 失敗時會 rollback。

**和 Go 版逐一比對**：兩個服務各用全新資料庫、`DEV_LOGIN=1` 啟動後：

```bash
uv run python scripts/diff_check.py http://127.0.0.1:18080 http://127.0.0.1:18000
```

涵蓋正常流程、越權、付費規則、各種異常輸入（JSON 後的多餘內容、時間與 base 上限、413、不合法 UTF-8、數千位數的 base、名稱含控制字元、未知欄位深層巢狀等）、額度、同源檢查、路由（404／405／路徑清理導向）、刪除與登出、限流（含偽造 `X-Forwarded-For`）。比對狀態碼、重要標頭與 body（token、expiresAt、X-Request-Id 換成佔位字串）。中間會停幾次等限流的權杖桶補滿，整組約 40 秒。

**Postman**：根目錄 collection 的 `baseUrl` 改成 `http://localhost:8000`：

```bash
npx -y newman run ../postman/kuankuaneh.postman_collection.json --env-var baseUrl=http://localhost:8000
```

### 實際結果（Python 3.14.9、uv 0.12.13、FastAPI 0.168.1、uvicorn 0.57.0、macOS arm64）

| 檢查 | 結果 |
|---|---|
| `uv run pytest -q` | `34 passed` |
| `diff_check.py`（Go 1.27.5 對 Python） | `共 154 個比對項目，0 個差異` |
| newman | 40 個請求、91 個斷言，0 失敗（Go 版跑同一份也是 0 失敗） |
| `docker build` ＋ `docker run` | `/healthz` 回 `200 {"status":"ok"}`，容器健康檢查 `healthy` |

## 和 Go 版刻意保留的差異

以下不影響 API 行為（狀態碼、標頭、body），是兩個執行環境本身的差別，沒有硬抹平：

| 項目 | Go 版 | Python 版 |
|---|---|---|
| 預設埠 | 8080 | 8000（兩版可同時跑） |
| 存取 log | `log/slog` JSON，時間含微秒 | 同樣的欄位（`request_id`、`method`、`path`、`status`、`dur_ms`），時間到秒；uvicorn 啟動與關機的訊息是純文字 |
| 連線逾時 | `ReadHeaderTimeout` 5 秒、讀寫各 15 秒、閒置 60 秒 | uvicorn 做不到讀取標頭與讀取 body 的逾時：慢慢送標頭或 body 的連線會一直佔著。能設的都設了：閒置 keep-alive 5 秒（`timeout_keep_alive`）、未收完的標頭最多緩衝 16KB（`h11_max_incomplete_event_size`）。**正式環境前面要放反向代理（nginx、Caddy 等）設讀取逾時** |
| 反向代理標頭 | 只看連線來源，不讀 `X-Forwarded-For` | 同 Go：`proxy_headers=False`（uvicorn 預設會採信 127.0.0.1 送來的 `X-Forwarded-For`，偽造它就能繞過登入限流）。放在反向代理後面時要改成只信任該代理，限流才看得到真實來源 |
| HTTP 協定層錯誤（請求列或標頭本身壞掉，進不到應用程式） | `net/http` 回純文字 400 | uvicorn／h11 回自己的純文字 400 |
| 優雅關機 | `srv.Shutdown`，給 5 秒 | `timeout_graceful_shutdown=5`，同樣 5 秒 |
| 映像 | `alpine`＋單一 binary | `python:3.14-slim`＋`.venv` |
