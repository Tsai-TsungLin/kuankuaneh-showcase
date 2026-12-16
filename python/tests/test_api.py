"""API 行為測試，逐一對應 Go 版 internal/api/api_test.go。"""

from __future__ import annotations

import hashlib
import socket
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import FastAPI

from tests.conftest import Env, Resp, expect, new_list


def test_happy_flow(env: Env) -> None:
    """正常流程：登入 → 看公版清單 → 建立清單 → 查詢 → 算進度 → 帶版本更新 → 刪除 → 刪除後不能復活。"""
    tok = env.login("alice")

    cat = env.do("GET", "/api/catalog", tok)
    expect(cat, 200)
    assert len(cat.body["items"]) == 24  # 15 個基本物品 + 寵物 5 + 潛水 4，滑雪未開放不給

    created = env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, new_list("trip-0001", [1]))
    expect(created, 201)
    l = created.body["list"]
    assert l["name"] == "東京五天", "名稱沒有去頭尾空白"
    assert "i:99" not in l["checks"], "值為 false 的勾選應該被丟掉"
    v1 = l["updatedAt"]

    expect(env.do("GET", "/api/me/lists/trip-0001", tok), 200)

    pg = env.do("GET", "/api/me/lists/trip-0001/progress", tok)
    expect(pg, 200)
    carry, checked = pg.body["bags"]
    # 隨身：證件 3 + 電子 2 + 自訂相機 1 = 6，勾了護照、機票 2 項
    assert carry == {"bag": "carryon", "checked": 2, "total": 6, "percent": 33}
    # 托運：衣物 3 + 盥洗 2 + 寵物（alice 擁有）2 = 7
    assert checked["total"] == 7 and pg.body["complete"] is False

    upd = new_list("trip-0001", [1])
    upd["updatedAt"] = 1  # 時鐘比較慢的裝置：版本照樣要遞增
    r = env.do("PUT", f"/api/me/lists/trip-0001?base={v1}", tok, upd)
    expect(r, 200)
    assert r.body["list"]["updatedAt"] == v1 + 1

    expect(env.do("GET", "/api/me/lists", tok), 200)
    expect(env.do("DELETE", "/api/me/lists/trip-0001", tok), 200)
    expect(env.do("DELETE", "/api/me/lists/trip-0001", tok), 200)  # 冪等
    expect(env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, new_list("trip-0001", None)), 410, "這份清單已經刪除")
    expect(env.do("GET", "/api/me/lists/trip-0001", tok), 404, "找不到這份清單")

    expect(env.do("POST", "/api/auth/logout", tok), 200)
    expect(env.do("GET", "/api/me", tok), 401, "登入狀態已失效，請重新登入")


def test_unauthenticated(env: Env) -> None:
    expect(env.do("GET", "/api/me/lists"), 401, "請先登入")
    expect(env.do("GET", "/api/me/lists", "forged-token"), 401, "登入狀態已失效，請重新登入")
    expect(env.do("POST", "/api/auth/dev-login", body={"handle": "mallory"}), 401, "帳號不存在")


def test_cross_user_access(env: Env) -> None:
    """越權：bob 拿 alice 的清單 id 讀、寫、刪，都碰不到 alice 的資料。"""
    alice, bob = env.login("alice"), env.login("bob")
    expect(env.do("PUT", "/api/me/lists/trip-0001?base=0", alice, new_list("trip-0001", None)), 201)

    expect(env.do("GET", "/api/me/lists/trip-0001", bob), 404, "找不到這份清單")
    expect(env.do("GET", "/api/me/lists/trip-0001/progress", bob), 404, "找不到這份清單")
    expect(env.do("DELETE", "/api/me/lists/trip-0001", bob), 200)  # 刪的是 bob 自己命名空間裡的 id
    expect(env.do("GET", "/api/me/lists/trip-0001", alice), 200)  # alice 的那份還在
    assert env.do("GET", "/api/me/lists", bob).body["lists"] == []


def test_version_conflict(env: Env) -> None:
    """重複操作與併發：同一份清單重複建立、拿舊版本寫入，都回 409 並附上伺服器那一份。"""
    tok = env.login("alice")
    first = env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, new_list("trip-0001", None))
    expect(first, 201)

    dup = env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, new_list("trip-0001", None))
    expect(dup, 409, "這份清單已在其他裝置修改，請合併後再送出")
    assert dup.body["conflict"] is True and dup.body["list"] is not None, f"衝突回應要附伺服器版：{dup.raw}"

    path = f"/api/me/lists/trip-0001?base={first.body['list']['updatedAt']}"
    expect(env.do("PUT", path, tok, new_list("trip-0001", None)), 200)
    expect(env.do("PUT", path, tok, new_list("trip-0001", None)), 409)  # 同一個 base 第二次就是舊的

    # 用戶端以為存在（base > 0），伺服器上卻沒有
    ghost = env.do("PUT", "/api/me/lists/trip-0002?base=5", tok, new_list("trip-0002", None))
    expect(ghost, 409)
    assert "list" in ghost.body and ghost.body["list"] is None, f"伺服器上沒有時 list 應為 null：{ghost.raw}"


def test_pack_rules(env: Env) -> None:
    """付費規則：沒買的付費專區、即將推出的專區都不能加入清單，公版清單也不給完整內容。"""
    bob = env.login("bob")
    put = lambda packs: env.do("PUT", "/api/me/lists/trip-0001?base=0", bob, new_list("trip-0001", packs))  # noqa: E731
    expect(put([1]), 403, "還沒有「寵物專區」的使用權")
    expect(put([3]), 403, "「滑雪專區」尚未開放")
    expect(put([99]), 400, "專區不正確")
    expect(put([2]), 201)  # 免費專區可以

    cat = env.do("GET", "/api/catalog", bob)
    assert all(it["name"] != "外出籠" for it in cat.body["items"]), "沒買寵物專區卻拿到完整物品"
    pet = cat.body["packs"][0]
    # 5 個物品裡「飼料」在國內與托運各一個，預覽去重後是 4 個名稱
    assert pet["usable"] is False and pet["itemCount"] == 5 and pet["preview"] == ["飼料", "牽繩", "外出籠", "便便袋"], pet


def test_bad_input(env: Env) -> None:
    tok = env.login("alice")

    def put(path: str, body: object) -> Resp:
        return env.do("PUT", path, tok, body)

    expect(put("/api/me/lists/trip-0001?base=0", "{not json"), 400, "格式錯誤")
    expect(env.do("POST", "/api/auth/dev-login", body='{"handle":"alice"} trailing'), 400, "格式錯誤")
    expect(put("/api/me/lists/trip-0001?base=10000000000000", new_list("trip-0001", None)), 400, "base 版本不正確")
    expect(put("/api/me/lists/trip-0001", new_list("trip-0001", None)), 400, "base 版本不正確")
    expect(put("/api/me/lists/trip-0001?base=-1", new_list("trip-0001", None)), 400, "base 版本不正確")
    # 數千位數：Python 的 int() 超過 4300 位會丟 ValueError，不能變成 500
    expect(put("/api/me/lists/trip-0001?base=" + "9" * 5000, new_list("trip-0001", None)), 400, "base 版本不正確")
    expect(put("/api/me/lists/trip-0001?base=+" + "0" * 20, new_list("trip-0001", None)), 400, "base 版本不正確")
    expect(put("/api/me/lists/bad!id?base=0", new_list("trip-0001", None)), 400, "清單 id 不正確")
    expect(put("/api/me/lists/trip-0002?base=0", new_list("trip-0001", None)), 400, "清單 id 與網址不一致")

    cases = [
        ("name", "", "名稱不能空白"),
        ("name", "長" * 41, "名稱最多 40 個字"),
        ("name", "a\x00b", "名稱含有不允許的字元"),
        ("name", "\u202eevil", "名稱含有不允許的字元"),
        ("name", "長" * 40 + "\x7f", "名稱含有不允許的字元"),  # 先查字元再查字數
        ("custom", [{"id": "cust-0001", "name": "相\u2066機", "bag": "carryon", "categoryId": 6}], "名稱含有不允許的字元"),
        ("type", "space", "旅遊類型不正確"),
        ("startDate", "2027/01/20", "出發日期格式不正確"),
        ("createdAt", 0, "清單時間不正確"),
        ("updatedAt", 9223372036854775807, "清單時間不正確"),
        ("checks", {"x:1": True}, "勾選項目不正確"),
        ("custom", [{"id": "cust-0001", "name": "相機", "bag": "domestic", "categoryId": 1}], "自訂物品內容不正確"),
    ]
    for field, value, msg in cases:
        l = new_list("trip-0001", None)
        l[field] = value
        expect(put("/api/me/lists/trip-0001?base=0", l), 400, msg)

    big = new_list("trip-0001", None)
    big["name"] = "a" * (70 << 10)
    expect(put("/api/me/lists/trip-0001?base=0", big), 413, "內容太大")


def test_custom_quota(env: Env) -> None:
    """額度：自訂物品名稱跨清單合併計算，超過 25 種擋下；已經在用的名稱不耗額度。"""
    tok = env.login("carol")

    def with_customs(list_id: str, start: int, end: int) -> dict[str, object]:
        l = new_list(list_id, None)
        l["custom"] = [
            {"id": f"cust-{i:04d}", "name": f"物品{i}", "bag": "carryon", "categoryId": 6} for i in range(start, end)
        ]
        return l

    expect(env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, with_customs("trip-0001", 0, 20)), 201)
    # 第二份：10 個裡有 5 個是同名（不耗額度），新增 5 種 → 剛好 25
    expect(env.do("PUT", "/api/me/lists/trip-0002?base=0", tok, with_customs("trip-0002", 15, 25)), 201)
    expect(
        env.do("PUT", "/api/me/lists/trip-0003?base=0", tok, with_customs("trip-0003", 25, 26)),
        400,
        "自訂物品已達上限（每人 25 種）",
    )
    expect(env.do("PUT", "/api/me/lists/trip-0003?base=0", tok, with_customs("trip-0003", 0, 3)), 201)


def test_cross_site_blocked(env: Env) -> None:
    tok = env.login("alice")
    expect(env.do("DELETE", "/api/me/lists/trip-0001", tok, headers={"Origin": "https://evil.example"}), 403, "不接受跨站請求")
    expect(env.do("DELETE", "/api/me/lists/trip-0001", tok, headers={"Sec-Fetch-Site": "cross-site"}), 403, "不接受跨站請求")


def test_login_rate_limit(env: Env) -> None:
    last = None
    for _ in range(15):
        last = env.do("POST", "/api/auth/dev-login", body={"handle": "alice"})
        if last.code == 429:
            break
    assert last is not None
    expect(last, 429, "嘗試太頻繁，請稍後再試")


def _exhaust_login_limit(env: Env) -> None:
    for _ in range(15):
        if env.do("POST", "/api/auth/dev-login", body={"handle": "alice"}).code == 429:
            return
    raise AssertionError("登入限流沒有生效")


def test_forwarded_for_ignored(env: Env) -> None:
    """限流只看連線來源：偽造 X-Forwarded-For／Forwarded 不會換到新的額度。"""
    _exhaust_login_limit(env)
    for h in ({"X-Forwarded-For": "203.0.113.7"}, {"X-Forwarded-For": "198.51.100.1, 127.0.0.1"}, {"Forwarded": "for=203.0.113.8"}):
        expect(env.do("POST", "/api/auth/dev-login", body={"handle": "alice"}, headers=h), 429, "嘗試太頻繁，請稍後再試")


def _post_without_body(url: str, path: str) -> bytes:
    """送出宣告 100 byte body 的請求標頭，但一個 byte 的 body 都不送，回傳收到的回應開頭。"""
    host, port = url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=3) as sk:
        sk.sendall(f"POST {path} HTTP/1.1\r\nHost: {host}\r\nContent-Length: 100\r\n\r\n".encode())
        return sk.recv(4096)


def test_login_checks_before_reading_body(make_app: Callable[..., FastAPI], serve: Callable[[FastAPI], Env]) -> None:
    """DEV_LOGIN 關閉（404）與超過限流（429）都要在讀 body 之前回應，不等 body 送完。"""
    off = serve(make_app(dev_login=False, seed=False))
    assert _post_without_body(off.url, "/api/auth/dev-login").startswith(b"HTTP/1.1 404 ")
    on = serve(make_app())
    _exhaust_login_limit(on)
    assert _post_without_body(on.url, "/api/auth/dev-login").startswith(b"HTTP/1.1 429 ")


def test_deep_json_like_go(env: Env) -> None:
    """未知欄位裡的深層巢狀同 Go 略過照常登入；超過 Go 的 10000 層上限才是格式錯誤。"""

    def login(depth: int) -> Resp:
        return env.do("POST", "/api/auth/dev-login", body='{"handle":"alice","ignored":' + "[" * depth + "]" * depth + "}")

    expect(login(1100), 200)
    expect(login(9999), 200)  # 加上外層物件剛好 10000 層
    expect(login(10000), 400, "格式錯誤")


def test_routing_errors_are_json(env: Env) -> None:
    expect(env.do("GET", "/api/nope"), 404, "找不到")
    r = env.do("POST", "/api/catalog")
    expect(r, 405, "不支援這個方法")
    assert r.headers["Allow"] == "GET, HEAD"


def test_panic_recovered(make_app: Callable[..., FastAPI], serve: Callable[[FastAPI], Env]) -> None:
    app = make_app()

    def boom() -> None:
        raise RuntimeError("boom")

    app.add_api_route("/boom", boom, methods=["GET"])
    r = serve(app).do("GET", "/boom")
    assert r.code == 500 and "系統忙碌" in r.raw and "boom" not in r.raw, f"panic 沒有被轉成泛用 500：{r.code} {r.raw}"


def test_dev_login_disabled(make_app: Callable[..., FastAPI], serve: Callable[[FastAPI], Env]) -> None:
    env = serve(make_app(dev_login=False, seed=False))
    r = env.do("POST", "/api/auth/dev-login", body='{"handle":"alice"}')
    assert r.code == 404, f"DEV_LOGIN 關閉時應 404，got {r.code}"


def test_concurrent_writes_same_base(env: Env) -> None:
    """併發：10 個請求同時帶同一個 base 寫入，只能有 1 個成功，其餘都是 409（不會互相蓋掉）。"""
    tok = env.login("alice")
    first = env.do("PUT", "/api/me/lists/trip-0001?base=0", tok, new_list("trip-0001", None))
    expect(first, 201)
    path = f"/api/me/lists/trip-0001?base={first.body['list']['updatedAt']}"

    gate = threading.Barrier(10)

    def write(_: int) -> int:
        with httpx.Client(base_url=env.url, timeout=10) as c:
            gate.wait()  # 10 條執行緒都準備好才一起送
            return c.put(path, json=new_list("trip-0001", None), headers={"Authorization": "Bearer " + tok}).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        count = Counter(pool.map(write, range(10)))
    assert count == {200: 1, 409: 9}, f"want 1 個 200、9 個 409，got {dict(count)}"


def test_response_headers(env: Env) -> None:
    """每個回應都帶 request id 與安全標頭；JSON 一律 no-store；公版清單因人而異要 Vary。"""
    r = env.do("GET", "/api/catalog")
    assert len(r.headers["X-Request-Id"]) == 16
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["Cache-Control"] == "no-store"
    assert r.headers["Content-Type"] == "application/json; charset=utf-8"
    assert r.headers["Vary"] == "Authorization"
    assert "server" not in r.headers
    assert r.raw.endswith("\n")


def test_session_stores_only_token_hash(
    make_app: Callable[..., FastAPI], serve: Callable[[FastAPI], Env], tmp_path: Path
) -> None:
    """資料庫只存 token 的 SHA-256，不存原文。"""
    tok = serve(make_app()).login("alice")
    with closing(sqlite3.connect(tmp_path / "test-0.db")) as db:
        rows = db.execute("SELECT token_hash FROM sessions").fetchall()
    assert rows == [(hashlib.sha256(tok.encode()).hexdigest(),)]
