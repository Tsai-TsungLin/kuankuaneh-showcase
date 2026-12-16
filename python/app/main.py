"""啟動款款欸展示版 API（Python 版）。

環境變數（與 Go 版相同，範例見 repo 根目錄 .env.example）：

    ADDR       監聽位址，例如 :8000 或 127.0.0.1:8000；沒設時看 PORT，預設 :8000
    DB_PATH    SQLite 檔案路徑，預設 ./data/showcase.db
    DEV_LOGIN  "1" 才開放 /api/auth/dev-login（展示用假登入）
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

import uvicorn

from app.api.server import Config, JsonLogFormatter, create_app
from app.store.store import Store


def listen_addr() -> tuple[str, int]:
    addr = os.environ.get("ADDR") or ":" + (os.environ.get("PORT") or "8000")
    host, _, port = addr.rpartition(":")
    return host.strip("[]") or "0.0.0.0", int(port)


def server_config(app: Any, host: str, port: int, **extra: Any) -> uvicorn.Config:
    """uvicorn 的設定。正式啟動與測試共用這一份，測試量到的就是正式行為。"""
    return uvicorn.Config(
        app,
        host=host,
        port=port,
        # 不信任 X-Forwarded-For／X-Forwarded-Proto：uvicorn 預設會採信 127.0.0.1 送來的這兩個標頭，
        # 用戶端改 X-Forwarded-For 就能換到新的登入限流額度。這個服務前面沒有可信任的反向代理。
        proxy_headers=False,
        # 存取 log 由中介層自己記（含 request id），關掉 uvicorn 的；也不送 Server 標頭，同 Go 版
        access_log=False,
        server_header=False,
        # 閒置的 keep-alive 連線 5 秒就關（uvicorn 沒有讀取標頭與 body 的逾時，能設的只有這個）
        timeout_keep_alive=5,
        # 一個請求的標頭還沒收完時最多緩衝 16KB，超過就斷線
        h11_max_incomplete_event_size=16 * 1024,
        # 收到關機訊號：停止收新連線，給進行中的請求 5 秒收尾
        timeout_graceful_shutdown=5,
        **extra,
    )


def main() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLogFormatter())
    log = logging.getLogger("kuankuaneh")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False

    db_path = os.environ.get("DB_PATH") or "./data/showcase.db"
    Path(db_path).parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    store = Store(db_path)
    store.seed()
    app = create_app(store, log, Config(dev_login=os.environ.get("DEV_LOGIN") == "1"))

    host, port = listen_addr()
    log.info("listening", extra={"fields": {"addr": f"{host}:{port}"}})
    try:
        uvicorn.Server(server_config(app, host, port)).run()
    finally:
        store.close()


if __name__ == "__main__":
    main()
