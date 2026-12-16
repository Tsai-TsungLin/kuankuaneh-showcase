"""路由與 handler。每支 handler 的檢查順序與 Go 版相同，錯誤的先後才會一致。

handler 用一般函式（不是 async）：FastAPI 會放進執行緒池跑，SQLite 的阻塞呼叫不會卡住事件迴圈。
body 由 async 的相依函式先讀進來（最多讀到上限多 1 byte），handler 在該檢查的時間點才解析。
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from app import gojson
from app.api.server import SESSION_TTL_MS, err, json_response
from app.domain import lists
from app.domain.progress import CatalogItem, compute_progress
from app.store.store import NotFound, Pack, Store, User

router = APIRouter()

BAGS = [
    {"id": lists.BAG_DOMESTIC, "name": "國內行李"},
    {"id": lists.BAG_CHECKED, "name": "托運行李"},
    {"id": lists.BAG_CARRYON, "name": "隨身行李"},
]


# ---------- 共用 ----------


@dataclass
class Body:
    data: bytes  # body 的前 64KB
    truncated: bool  # body 實際上超過 64KB


async def read_body(request: Request) -> Body:
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > lists.MAX_BYTES:
            break
    return Body(bytes(buf[: lists.MAX_BYTES]), len(buf) > lists.MAX_BYTES)


def parse_json(body: Body) -> Any:
    """超過上限回 413，格式錯誤回 400。"""
    try:
        return gojson.read_first_value(body.data, body.truncated)
    except gojson.TooLarge:
        raise err(413, "內容太大") from None
    except gojson.BadFormat:
        raise err(400, "格式錯誤") from None


def parse_into(body: Body, obj: Any, fields: dict[str, Any]) -> Any:
    """解析 body 並依欄位型別寫進 obj；型別不符同樣回 400「格式錯誤」。"""
    try:
        return gojson.decode_fields(obj, parse_json(body), fields)
    except gojson.BadFormat:
        raise err(400, "格式錯誤") from None


def store_of(request: Request) -> Store:
    return request.app.state.store


def bearer(request: Request) -> str:
    """取出 Authorization: Bearer <token>；沒帶回空字串。"""
    h = request.headers.get("authorization", "")
    return lists.trim_space(h[len("Bearer ") :]) if h.startswith("Bearer ") else ""


@dataclass
class Session:
    user: User
    token: str


def current_user(request: Request) -> Session:
    """要求登入：token 必須存在且未過期，否則 401。"""
    tok = bearer(request)
    if tok == "":
        raise err(401, "請先登入")
    try:
        return Session(store_of(request).user_by_session(tok), tok)
    except NotFound:
        raise err(401, "登入狀態已失效，請重新登入") from None


def usable(p: Pack, owned: set[int]) -> bool:
    """付費規則的唯一判斷點：免費專區人人可用；付費專區要買過；即將推出的誰都不能用。"""
    return p.status == "free" or (p.status == "paid" and p.id in owned)


def path_id(request: Request) -> str:
    """取出網址上的清單 id 並檢查格式。"""
    list_id = request.path_params["id"]
    if not lists.valid_id(list_id):
        raise err(400, "清單 id 不正確")
    return list_id


def client_ip(request: Request) -> str:
    # 只看連線來源。這個服務前面沒有可信任的反向代理，所以刻意不讀 X-Forwarded-For（用戶端可以偽造）。
    return request.client.host if request.client else ""


def write_limited(request: Request, user: User) -> None:
    if not request.app.state.limiter.allow(f"write/{user.id}", 5, 30):
        raise err(429, "操作太頻繁，請稍後再試")


_BASE_RE = re.compile(r"[+-]?[0-9]+")


def parse_base(request: Request) -> int:
    # 同 Go 的 strconv.ParseInt：可帶正負號、不接受空白與底線；同名參數取第一個
    values = request.query_params.getlist("base")
    raw = values[0] if values else ""
    # 超過 19 位數一定超出 int64（Go 回範圍錯誤）；先擋掉，int() 也不會碰到 Python 的位數上限而丟 ValueError
    if _BASE_RE.fullmatch(raw) is None or len(raw.lstrip("+-")) > 19:
        raise err(400, "base 版本不正確")
    try:
        n = int(raw)
    except ValueError:
        raise err(400, "base 版本不正確") from None
    if not 0 <= n <= lists.MAX_TIME:
        raise err(400, "base 版本不正確")
    return n


# ---------- 端點 ----------


@router.api_route("/healthz", methods=["GET", "HEAD"])
def healthz(request: Request) -> Response:
    try:
        store_of(request).ping()
    except Exception:
        request.app.state.log.exception("healthz")
        raise err(503, "資料庫無法連線") from None
    return json_response(200, {"status": "ok"})


@router.api_route("/api/catalog", methods=["GET", "HEAD"])
def catalog(request: Request) -> Response:
    """公版清單。登入可選：帶 token 時依擁有的專區決定能看到哪些內容。

    不能用的專區只給物品數量與最多 5 個名稱的預覽，完整的物品 id 與分類拿不到。
    """
    st = store_of(request)
    owned: set[int] = set()
    if tok := bearer(request):
        try:
            owned = set(st.user_by_session(tok).owned_packs)
        except NotFound:
            raise err(401, "登入狀態已失效，請重新登入") from None
    c = st.load_catalog()
    is_open = {p.id: usable(p, owned) for p in c.packs}
    cat_pack = {cat.id: cat.pack_id for cat in c.categories}
    count: dict[int, int] = {}
    names: dict[int, list[str]] = {}
    for it in c.items:
        if p := cat_pack.get(it.category_id, 0):
            count[p] = count.get(p, 0) + 1
            # 同一個專區在不同行李位置可能有同名物品（例如國內與托運都有「飼料」），預覽只列一次
            preview = names.setdefault(p, [])
            if len(preview) < 5 and it.name not in preview:
                preview.append(it.name)

    out: dict[str, Any] = {"bags": BAGS, "categories": [], "items": [], "packs": []}
    for cat in c.categories:
        if cat.pack_id and not is_open.get(cat.pack_id, False):
            continue
        out["categories"].append({"id": cat.id, "bag": cat.bag, "name": cat.name, "packId": cat.pack_id or None})
    for it in c.items:
        p = cat_pack.get(it.category_id, 0)
        if p and not is_open.get(p, False):
            continue
        out["items"].append({"id": it.id, "categoryId": it.category_id, "name": it.name})
    for p in c.packs:
        out["packs"].append(
            {
                "id": p.id,
                "slug": p.slug,
                "name": p.name,
                "status": p.status,
                "priceTwd": p.price_twd,
                "owned": p.id in owned,
                "usable": is_open[p.id],
                "itemCount": count.get(p.id, 0),
                "preview": [] if is_open[p.id] else names.get(p.id, []),
            }
        )
    # 內容因人而異（擁有的專區不同），不可以被共用快取存下來
    return json_response(200, out, {"Vary": "Authorization"})


async def login_body(request: Request) -> Body:
    """DEV_LOGIN 開關與登入限流在讀 body 之前判斷（順序同 Go：關閉 404 → 超過限流 429 → 讀 body）。

    先讀 body 的話，不送完 body 的請求能一直佔著連線，被限流的來源也還是要等它慢慢送完。
    """
    state = request.app.state
    if not state.cfg.dev_login:
        raise err(404, "找不到")
    if not state.limiter.allow(f"login/{client_ip(request)}", 1, 10):
        raise err(429, "嘗試太頻繁，請稍後再試")
    return await read_body(request)


@router.post("/api/auth/dev-login")
def dev_login(request: Request, body: Body = Depends(login_body)) -> Response:
    """展示用的假登入：用 seed 的帳號代號換一個 session token。

    正式產品這裡是 LINE／Google OAuth；展示版換成這支，評審才能不靠第三方帳號用 Postman 測。
    DEV_LOGIN 沒開時整支回 404，跟不存在一樣。
    """
    state = request.app.state
    req = parse_into(body, _LoginBody(), _LOGIN_FIELDS)
    handle = lists.trim_space(req.handle)
    if handle == "" or len(handle.encode()) > 32:
        raise err(400, "帳號代號不正確")
    st = store_of(request)
    try:
        user = st.user_by_handle(handle)
    except NotFound:
        raise err(401, "帳號不存在") from None
    tok = secrets.token_urlsafe(32)
    expires = state.now_ms() + SESSION_TTL_MS
    st.create_session(user.id, tok, expires)
    return json_response(200, {"expiresAt": expires, "token": tok, "user": user.to_json()})


@dataclass
class _LoginBody:
    handle: str = ""


_LOGIN_FIELDS = {"HANDLE": ("handle", gojson.as_str)}


@router.post("/api/auth/logout")
def logout(request: Request, s: Session = Depends(current_user)) -> Response:
    store_of(request).delete_session(s.token)
    return json_response(200, {"ok": True})


@router.api_route("/api/me", methods=["GET", "HEAD"])
def me(s: Session = Depends(current_user)) -> Response:
    return json_response(200, {"user": s.user.to_json()})


@router.api_route("/api/me/lists", methods=["GET", "HEAD"])
def get_lists(request: Request, s: Session = Depends(current_user)) -> Response:
    ls = store_of(request).lists(s.user.id)
    return json_response(200, {"lists": [l.to_json() for l in ls]})


@router.api_route("/api/me/lists/{id}", methods=["GET", "HEAD"])
def get_list(request: Request, s: Session = Depends(current_user)) -> Response:
    """只查自己的清單：別人的清單 id 一律 404，不透露「存在但不是你的」。"""
    list_id = path_id(request)
    l = store_of(request).get_list(s.user.id, list_id)
    return json_response(200, {"list": l.to_json()})


@router.put("/api/me/lists/{id}")
def put_list(request: Request, s: Session = Depends(current_user), body: Body = Depends(read_body)) -> Response:
    """建立或更新一份清單（樂觀鎖，規則見 Store.put_list）。"""
    list_id = path_id(request)
    write_limited(request, s.user)
    base = parse_base(request)
    l = parse_into(body, lists.TripList(), lists.LIST_FIELDS)
    lists.normalize(l)
    if l.id != list_id:
        raise err(400, "清單 id 與網址不一致")
    check_packs(store_of(request), l.packs or [], s.user)
    res = store_of(request).put_list(s.user.id, l, base)
    return json_response(201 if res.created else 200, {"conflict": False, "list": res.list.to_json()})


def check_packs(st: Store, ids: list[int], user: User) -> None:
    """付費規則：清單只能加入「現在能用」的專區。不存在 400、即將推出或沒買 403。"""
    if not ids:
        return
    by_id = {p.id: p for p in st.load_catalog().packs}
    owned = set(user.owned_packs)
    for pid in ids:
        p = by_id.get(pid)
        if p is None:
            raise err(400, "專區不正確")
        if p.status == "coming_soon":
            raise err(403, f"「{p.name}」尚未開放")
        if not usable(p, owned):
            raise err(403, f"還沒有「{p.name}」的使用權")


@router.delete("/api/me/lists/{id}")
def delete_list(request: Request, s: Session = Depends(current_user)) -> Response:
    list_id = path_id(request)
    write_limited(request, s.user)
    store_of(request).delete_list(s.user.id, list_id)
    return json_response(200, {"ok": True})


@router.api_route("/api/me/lists/{id}/progress", methods=["GET", "HEAD"])
def progress(request: Request, s: Session = Depends(current_user)) -> Response:
    """依目前的公版清單與擁有權算出打包進度。"""
    list_id = path_id(request)
    st = store_of(request)
    l = st.get_list(s.user.id, list_id)
    c = st.load_catalog()
    owned = set(s.user.owned_packs)
    usable_packs = {p.id for p in c.packs if usable(p, owned)}
    cat_of = {cat.id: (cat.bag, cat.pack_id) for cat in c.categories}
    items = [CatalogItem(it.id, *cat_of.get(it.category_id, ("", 0))) for it in c.items]
    return json_response(200, compute_progress(l, items, usable_packs))
