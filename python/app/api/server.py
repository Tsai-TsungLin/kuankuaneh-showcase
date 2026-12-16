"""HTTP 層的骨架：建立 app、中介層（panic 回收、request id、安全標頭、同源檢查、路徑清理）、錯誤回應。

錯誤一律回 {"error":"中文訊息"}；內部錯誤細節只寫 log，不回給用戶端。
FastAPI 預設的 {"detail": ...} 與 422 都不會出現：body 由 handler 自己讀、自己驗證，
路由層的 404／405 也由這裡的例外處理器改寫成 JSON。
"""

from __future__ import annotations

import html
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.routing import Match

from app import gojson
from app.api.ratelimit import Limiter
from app.domain.lists import UserError
from app.store.store import Conflict, Deleted, NotFound, Store, TooMany

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

SESSION_TTL_MS = 24 * 60 * 60 * 1000
INTERNAL_ERROR = "系統忙碌，請稍後再試"


@dataclass
class Config:
    dev_login: bool = False  # 開放 /api/auth/dev-login（展示用的假登入）


class ApiError(Exception):
    """handler 丟出這個例外，由例外處理器轉成 JSON 回應。"""

    def __init__(self, status: int, body: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        super().__init__(status)
        self.status = status
        self.body = body
        self.headers = headers or {}


def err(status: int, msg: str) -> ApiError:
    return ApiError(status, {"error": msg})


def json_response(status: int, body: Any, headers: dict[str, str] | None = None) -> Response:
    """同 Go 版的 writeJSON：JSON 編碼規則跟 Go 一樣、結尾換行，而且一律不給快取。"""
    h = {"Cache-Control": "no-store", **(headers or {})}
    return Response((gojson.marshal(body) + "\n").encode(), status, headers=h, media_type="application/json; charset=utf-8")


# ---------- 中介層 ----------

_SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
]
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


async def _send_response(send: Send, resp: Response) -> None:
    await send({"type": "http.response.start", "status": resp.status_code, "headers": resp.raw_headers})
    await send({"type": "http.response.body", "body": resp.body})


def _routing_path(raw: bytes) -> str:
    """逐段解碼網址路徑，但段落裡的 %2F 保留不解。

    Go 的路由是一段一段比對，%2F 屬於同一段（id 會是 "a/b"，格式檢查回 400）；
    Starlette 預設先整段解碼，%2F 會變成真的斜線而多出一段（變 404）。這裡改成跟 Go 一樣。
    """
    return "/".join(unquote(seg).replace("/", "%2F") for seg in raw.decode("latin-1").split("/"))


def _clean_path(p: str) -> str:
    """同 Go ServeMux 的 cleanPath：處理 . 與 ..、合併連續斜線，保留結尾斜線。"""
    if not p.startswith("/"):
        p = "/" + p
    parts: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    np = "/" + "/".join(parts)
    if p.endswith("/") and np != "/":
        np += "/"
    return np


_PATH_SAFE = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~$&+,/:;=@")


def _go_path_escape(p: str) -> str:
    # Go 的 url.URL{Path: p}.String() 的跳脫規則（含 % 本身）
    return "".join(chr(c) if c in _PATH_SAFE else f"%{c:02X}" for c in p.encode())


class GoCompatMiddleware:
    """對應 Go 版的中介層鏈：panic 回收 → request id 與存取 log → 安全標頭 → 同源檢查 → 路由。

    用純 ASGI 寫而不是 BaseHTTPMiddleware：要在回應開始前補標頭，也要接住任何例外改回 500。
    """

    def __init__(self, app: Any, routes: list[Any], log: logging.Logger) -> None:
        self.app = app
        self.routes = routes
        self.log = log

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start = time.monotonic()
        rid = secrets.token_hex(8)
        status = 0
        started = False

        async def send_with_headers(msg: Message) -> None:
            nonlocal status, started
            if msg["type"] == "http.response.start":
                started, status = True, msg["status"]
                msg = {**msg, "headers": [*msg.get("headers", []), (b"x-request-id", rid.encode()), *_SECURITY_HEADERS]}
            await send(msg)

        raw_path = scope.get("raw_path") or scope["path"].encode()
        scope["path"] = _routing_path(raw_path)
        try:
            early = self._precheck(scope, raw_path.decode("latin-1"))
            if early is not None:
                await _send_response(send_with_headers, early)
            else:
                await self.app(scope, receive, send_with_headers)
        except Exception:
            # 任何未預期的例外：寫 log（含 stack），回 500 泛用訊息，行程不中斷
            self.log.exception("panic", extra={"fields": {"request_id": rid, "path": scope["path"]}})
            if not started:
                await _send_response(send_with_headers, json_response(500, {"error": INTERNAL_ERROR}))
        finally:
            self.log.info(
                "request",
                extra={
                    "fields": {
                        "request_id": rid,
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status,
                        "dur_ms": int((time.monotonic() - start) * 1000),
                    }
                },
            )

    def _precheck(self, scope: Scope, escaped: str) -> Response | None:
        """進路由前就能決定的回應：跨站寫入擋下、不乾淨的路徑導向清理後的路徑。"""
        method = scope["method"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in reversed(scope["headers"])}

        # 擋跨站的寫入請求（CSRF 的第二道防線；第一道是 token 放在 Authorization 標頭，瀏覽器不會自動帶）。
        # 瀏覽器送的跨站請求會帶 Sec-Fetch-Site: cross-site 或不同網域的 Origin；Postman、curl 不帶 Origin，照常放行。
        if method not in _SAFE_METHODS:
            if headers.get("sec-fetch-site") == "cross-site":
                return json_response(403, {"error": "不接受跨站請求"})
            origin = headers.get("origin", "")
            if origin and _origin_host(origin) != headers.get("host", ""):
                return json_response(403, {"error": "不接受跨站請求"})

        # 同 Go ServeMux：路徑含 . .. 或連續斜線時，清理後對得到路由就 307 導過去，對不到就 404
        cleaned = _clean_path(escaped)
        if cleaned == escaped:
            return None
        sub = {**scope, "path": _routing_path(cleaned.encode("latin-1"))}
        if not any(r.matches(sub)[0] == Match.FULL for r in self.routes):
            return json_response(404, {"error": "找不到"})
        loc = _go_path_escape(cleaned)
        if scope.get("query_string"):
            loc += "?" + scope["query_string"].decode("latin-1")
        if method in ("GET", "HEAD"):
            body = f'<a href="{html.escape(loc)}">Temporary Redirect</a>.\n\n'.encode()
            return Response(body, 307, headers={"Location": loc}, media_type="text/html; charset=utf-8")
        return Response(b"", 307, headers={"Location": loc})


def _origin_host(origin: str) -> str | None:
    """取出 Origin 的 host（含埠號）；解析不了回 None。"""
    try:
        parts = urlsplit(origin)
        _ = parts.port  # 埠號不是數字時會丟 ValueError，同 Go 的 url.Parse 失敗
    except ValueError:
        return None
    return parts.netloc.rpartition("@")[2]


# ---------- 例外處理 ----------


def _allowed_methods(routes: list[Any], path: str) -> str:
    """同 Go ServeMux 的 Allow 標頭：路徑對得上的所有路由的方法，排序後以逗號連接。"""
    methods: set[str] = set()
    for r in routes:
        if r.path_regex.match(path):
            methods |= r.methods
    return ", ".join(sorted(methods))


def _install_error_handlers(app: FastAPI, routes: list[Any]) -> None:
    async def on_api_error(_: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return json_response(exc.status, exc.body, exc.headers)

    async def on_http_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code == 405:
            return json_response(405, {"error": "不支援這個方法"}, {"Allow": _allowed_methods(routes, request.scope["path"])})
        if exc.status_code == 404:
            return json_response(404, {"error": "找不到"})
        return json_response(exc.status_code, {"error": "格式錯誤"})

    async def on_validation_error(_: Request, __: Exception) -> Response:
        # handler 不宣告會被 FastAPI 驗證的參數，理論上不會走到這裡；留著確保 422 不會出現
        return json_response(400, {"error": "格式錯誤"})

    # 領域層的可預期錯誤：轉成對應狀態碼與中文訊息。其他例外一律由中介層回 500，細節只寫 log。
    async def on_user_error(_: Request, exc: Exception) -> Response:
        assert isinstance(exc, UserError)
        return json_response(400, {"error": exc.msg})

    async def on_conflict(_: Request, exc: Exception) -> Response:
        assert isinstance(exc, Conflict)
        cur = None if exc.current is None else exc.current.to_json()
        return json_response(409, {"conflict": True, "error": "這份清單已在其他裝置修改，請合併後再送出", "list": cur})

    async def on_deleted(_: Request, __: Exception) -> Response:
        return json_response(410, {"deleted": True, "error": "這份清單已經刪除"})

    async def on_not_found(_: Request, __: Exception) -> Response:
        return json_response(404, {"error": "找不到這份清單"})

    async def on_too_many(_: Request, __: Exception) -> Response:
        return json_response(400, {"error": "清單最多 200 份"})

    app.add_exception_handler(UserError, on_user_error)
    app.add_exception_handler(Conflict, on_conflict)
    app.add_exception_handler(Deleted, on_deleted)
    app.add_exception_handler(NotFound, on_not_found)
    app.add_exception_handler(TooMany, on_too_many)
    app.add_exception_handler(ApiError, on_api_error)
    app.add_exception_handler(StarletteHTTPException, on_http_error)
    app.add_exception_handler(RequestValidationError, on_validation_error)


# ---------- 組裝 ----------


class JsonLogFormatter(logging.Formatter):
    """一行一筆 JSON log；只記方法、路徑、狀態與耗時，不記 body、不記 token。"""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "msg": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        if record.exc_info:
            out["stack"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def create_app(store: Store, log: logging.Logger, cfg: Config, now_ms: Callable[[], int] | None = None) -> FastAPI:
    from app.api import handlers

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.state.store = store
    app.state.log = log
    app.state.cfg = cfg
    app.state.limiter = Limiter()
    app.state.now_ms = now_ms or (lambda: time.time_ns() // 1_000_000)
    app.include_router(handlers.router)
    # 路由表直接取 handlers.router 的（攤平的清單），算 Allow 標頭與路徑清理時用
    routes = list(handlers.router.routes)
    _install_error_handlers(app, routes)
    app.add_middleware(GoCompatMiddleware, routes=routes, log=log)
    return app
