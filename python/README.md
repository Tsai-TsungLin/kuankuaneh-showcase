# Python 版

Python 版（FastAPI）在 **`python` 分支**，不在 master。兩個版本的端點、狀態碼、錯誤訊息、資料模型與假帳號完全一致，同一份 Postman collection 兩邊都能跑。

| | master（這裡） | `python` 分支 |
|---|---|---|
| 實作 | Go（`golang/`） | FastAPI（`python/`） |
| 預設埠 | 8080 | 8000 |
| API 規格 | [`docs/api.md`](../docs/api.md) | 同一份 |

## 切過去

```bash
git checkout python
cat python/README.md      # 環境需求、啟動、測試指令
```

切回 Go 版：`git checkout master`。

用 Postman 打 Python 版：把 collection 變數 `baseUrl` 改成 `http://localhost:8000`（見 [`postman/README.md`](../postman/README.md)）。
