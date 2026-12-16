"""測試用的完整伺服器：每個測試各自一份 SQLite 檔與一個真的 uvicorn，跟 Go 版的 httptest.NewServer 一樣走真實 HTTP。"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI

from app.api.server import Config, create_app
from app.main import server_config
from app.store.store import Store

LOG = logging.getLogger("kuankuaneh-test")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


@dataclass
class Resp:
    code: int
    body: Any
    raw: str
    headers: httpx.Headers


class Running:
    """背景執行緒裡跑的 uvicorn。"""

    def __init__(self, app: FastAPI) -> None:
        self.server = uvicorn.Server(server_config(app, "127.0.0.1", 0, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline or not self.thread.is_alive():
                raise RuntimeError("uvicorn 沒有啟動")
            time.sleep(0.01)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


class Env:
    def __init__(self, url: str) -> None:
        self.url = url
        self.client = httpx.Client(base_url=url, timeout=10)

    def do(self, method: str, path: str, token: str = "", body: Any = None, headers: dict[str, str] | None = None) -> Resp:
        h = dict(headers or {})
        if token:
            h["Authorization"] = "Bearer " + token
        content = None
        if isinstance(body, str):
            content = body.encode()
        elif body is not None:
            content = json.dumps(body, ensure_ascii=False).encode()
        r = self.client.request(method, path, content=content, headers=h)
        try:
            parsed = r.json()
        except ValueError:
            parsed = None
        return Resp(r.status_code, parsed, r.text, r.headers)

    def login(self, handle: str) -> str:
        r = self.do("POST", "/api/auth/dev-login", body={"handle": handle})
        assert r.code == 200, f"login {handle}: {r.code} {r.raw}"
        return r.body["token"]


@pytest.fixture
def make_app(tmp_path: Path) -> Iterator[Callable[..., FastAPI]]:
    stores: list[Store] = []

    def make(dev_login: bool = True, seed: bool = True) -> FastAPI:
        st = Store(str(tmp_path / f"test-{len(stores)}.db"))
        stores.append(st)
        if seed:
            st.seed()
        return create_app(st, LOG, Config(dev_login=dev_login))

    yield make
    for st in stores:
        st.close()


@pytest.fixture
def serve() -> Iterator[Callable[[FastAPI], Env]]:
    running: list[tuple[Running, Env]] = []

    def start(app: FastAPI) -> Env:
        r = Running(app)
        e = Env(r.url)
        running.append((r, e))
        return e

    yield start
    for r, e in running:
        e.client.close()
        r.stop()


@pytest.fixture
def env(make_app: Callable[..., FastAPI], serve: Callable[[FastAPI], Env]) -> Env:
    return serve(make_app())


def new_list(list_id: str, packs: list[int] | None) -> dict[str, Any]:
    return {
        "id": list_id,
        "name": "  東京五天  ",
        "type": "international",
        "startDate": "2027-01-20",
        "packs": packs,
        "checks": {"i:11": True, "i:12": True, "i:99": False},
        "custom": [{"id": "cust-0001", "name": "相機", "bag": "carryon", "categoryId": 6}],
        "createdAt": 1767000000000,
        "updatedAt": 1767000000000,
    }


def expect(r: Resp, code: int, err_msg: str = "") -> None:
    assert r.code == code, f"status = {r.code}, want {code}; body {r.raw}"
    if err_msg:
        assert r.body["error"] == err_msg, f"error = {r.body.get('error')!r}, want {err_msg!r}"
