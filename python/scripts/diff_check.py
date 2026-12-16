"""對 Go 版與 Python 版送同一組請求，比對狀態碼、重要標頭與 body，列出所有差異。

用法（兩個服務都要用全新的資料庫、DEV_LOGIN=1 啟動）：

    uv run python scripts/diff_check.py http://127.0.0.1:18080 http://127.0.0.1:18000

只用標準庫，逐位元組比對 body（含 key 順序、跳脫、結尾換行）；
動態值（token、expiresAt、X-Request-Id）換成佔位字串後再比。全部一致時結束碼 0，否則 1。
整組跑一次約 40 秒：中間會停幾次等限流的權杖桶補滿，避免正常案例被 429 打斷。
"""

from __future__ import annotations

import http.client
import json
import re
import sys
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

COMPARED_HEADERS = (
    "content-type",
    "cache-control",
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
    "vary",
    "allow",
    "location",
)


class Client:
    def __init__(self, base: str) -> None:
        u = urlsplit(base)
        self.host, self.port = u.hostname or "127.0.0.1", u.port or 80
        self.records: list[tuple[str, Any]] = []

    @property
    def origin(self) -> str:
        return f"http://{self.host}:{self.port}"

    def raw(self, method: str, path: str, token: str = "", body: Any = None, headers: dict[str, str] | None = None):
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            data = body.encode()
        else:
            data = body
        h = dict(headers or {})
        if token:
            h["Authorization"] = "Bearer " + token
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
        finally:
            conn.close()

    def do(self, name: str, method: str, path: str, token: str = "", body: Any = None, headers: dict[str, str] | None = None) -> dict[str, Any]:
        status, hdr, raw = self.raw(method, path, token, body, headers)
        text = raw.decode("utf-8", "replace")
        text = re.sub(r'"token":"[A-Za-z0-9_-]{43}"', '"token":"<token>"', text)
        text = re.sub(r'"expiresAt":\d+', '"expiresAt":"<ts>"', text)
        rid = hdr.get("x-request-id", "")
        rec = {
            "status": status,
            "headers": {k: hdr[k] for k in COMPARED_HEADERS if k in hdr},
            "x-request-id": "<16 hex>" if re.fullmatch(r"[0-9a-f]{16}", rid) else rid,
            "server-header": hdr.get("server"),
            "body": text,
        }
        self.records.append((name, rec))
        try:
            return json.loads(raw)
        except ValueError:
            return {}

    def note(self, name: str, value: Any) -> None:
        self.records.append((name, value))


def new_list(list_id: str, packs: list[int] | None = None, **over: Any) -> dict[str, Any]:
    l = {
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
    l.update(over)
    return l


def list_id_of(body: Any) -> str:
    """異常案例的網址 id 用 body 裡最後一個清單 id（同名欄位以最後一個為準），沒有就用 trip-0001。"""
    if isinstance(body, dict):
        return body["id"]
    text = body.decode("latin-1") if isinstance(body, bytes) else body
    ids = re.findall(r'"id":"(trip-\d{4})"', text)
    return ids[-1] if ids else "trip-0001"


def scenario(c: Client, pause: Callable[[float], None]) -> None:
    login = lambda name, body: c.do(name, "POST", "/api/auth/dev-login", body=body)  # noqa: E731

    # ---- 登入（每 IP 瞬間 10 次）----
    alice = login("login alice", {"handle": "alice"}).get("token", "")
    bob = login("login bob", {"handle": "bob"}).get("token", "")
    carol = login("login carol", {"handle": "carol"}).get("token", "")

    # ---- 基本與認證 ----
    c.do("healthz", "GET", "/healthz")
    c.do("healthz HEAD", "HEAD", "/healthz")
    c.do("catalog 未登入", "GET", "/api/catalog")
    c.do("catalog HEAD", "HEAD", "/api/catalog")
    c.do("catalog 假 token", "GET", "/api/catalog", "forged")
    c.do("catalog alice", "GET", "/api/catalog", alice)
    c.do("catalog bob", "GET", "/api/catalog", bob)
    c.do("catalog carol", "GET", "/api/catalog", carol)
    c.do("me alice", "GET", "/api/me", alice)
    c.do("me 沒 token", "GET", "/api/me")
    c.do("me 假 token", "GET", "/api/me", "forged-token")
    c.do("me 小寫 bearer", "GET", "/api/me", headers={"Authorization": "bearer " + alice})
    c.do("me Bearer 只有空白", "GET", "/api/me", headers={"Authorization": "Bearer    "})
    c.do("me Bearer 前後空白", "GET", "/api/me", headers={"Authorization": "Bearer  " + alice + "  "})

    # ---- 路由 ----
    c.do("404", "GET", "/api/nope")
    c.do("405 POST catalog", "POST", "/api/catalog")
    c.do("405 PATCH list", "PATCH", "/api/me/lists/trip-0001")
    c.do("405 OPTIONS catalog", "OPTIONS", "/api/catalog")
    c.do("405 POST progress", "POST", "/api/me/lists/trip-0001/progress")
    c.do("結尾斜線 lists/", "GET", "/api/me/lists/", alice)
    c.do("結尾斜線 healthz/", "GET", "/healthz/")
    c.do("/docs 不存在", "GET", "/docs")
    c.do("/openapi.json 不存在", "GET", "/openapi.json")
    c.do("雙斜線導向", "GET", "//api/catalog?x=1")
    c.do("點點導向", "GET", "/api/me/../catalog")
    c.do("雙斜線 POST", "POST", "//api/catalog")
    c.do("%2F 在 id 裡", "GET", "/api/me/lists/trip-0001%2Fx", alice)
    c.do("%2F 在 id 裡 progress", "GET", "/api/me/lists/a%2Fbcdefghi/progress", alice)
    c.do("%2D 解碼後合法", "GET", "/api/me/lists/trip%2D0404", alice)

    # ---- 正常流程（alice）----
    c.do("lists 空", "GET", "/api/me/lists", alice)
    r = c.do("建立 trip-0001", "PUT", "/api/me/lists/trip-0001?base=0", alice, new_list("trip-0001", [1]))
    v1 = r.get("list", {}).get("updatedAt", 0)
    c.do("查 trip-0001", "GET", "/api/me/lists/trip-0001", alice)
    c.do("HEAD trip-0001", "HEAD", "/api/me/lists/trip-0001", alice)
    c.do("進度 trip-0001", "GET", "/api/me/lists/trip-0001/progress", alice)
    c.do("更新（慢時鐘）", "PUT", f"/api/me/lists/trip-0001?base={v1}", alice, new_list("trip-0001", [1], updatedAt=1, createdAt=5))
    c.do("重複建立 409", "PUT", "/api/me/lists/trip-0001?base=0", alice, new_list("trip-0001"))
    c.do("舊 base 409", "PUT", f"/api/me/lists/trip-0001?base={v1}", alice, new_list("trip-0001"))
    c.do("幽靈 base 409", "PUT", "/api/me/lists/trip-0002?base=5", alice, new_list("trip-0002"))
    c.do("國內清單", "PUT", "/api/me/lists/home-0001?base=0", alice,
         new_list("home-0001", [2, 2, 1], type="domestic", custom=[{"id": "cust-0002", "name": "Camera ", "bag": "domestic", "categoryId": 1}], checks={"i:1": True, "c:cust-0002": True, "i:16": True}))
    c.do("國內進度", "GET", "/api/me/lists/home-0001/progress", alice)
    c.do("lists 兩份", "GET", "/api/me/lists", alice)

    # ---- 越權與付費規則（bob）----
    c.do("bob 讀 alice", "GET", "/api/me/lists/trip-0001", bob)
    c.do("bob 進度 alice", "GET", "/api/me/lists/trip-0001/progress", bob)
    c.do("bob 刪自己命名空間", "DELETE", "/api/me/lists/trip-0001", bob)
    c.do("alice 仍在", "GET", "/api/me/lists/trip-0001", alice)
    c.do("bob 寵物 403", "PUT", "/api/me/lists/trip-0003?base=0", bob, new_list("trip-0003", [1]))
    c.do("bob 滑雪 403", "PUT", "/api/me/lists/trip-0003?base=0", bob, new_list("trip-0003", [3]))
    c.do("bob 不存在專區 400", "PUT", "/api/me/lists/trip-0003?base=0", bob, new_list("trip-0003", [99]))
    c.do("bob 潛水 201", "PUT", "/api/me/lists/trip-0003?base=0", bob, new_list("trip-0003", [2]))
    c.do("bob 進度", "GET", "/api/me/lists/trip-0003/progress", bob)

    # ---- 異常輸入（alice，寫入每人瞬間 30 次，先等補滿）----
    pause(6)
    bad: list[tuple[str, str, Any]] = [
        ("不是 JSON", "?base=0", "{not json"),
        ("空 body", "?base=0", ""),
        ("body null", "?base=0", "null"),
        ("body 陣列", "?base=0", "[]"),
        ("body 字串", "?base=0", '"x"'),
        ("JSON 後有多餘內容", "?base=0", json.dumps(new_list("trip-0001")) + " trailing"),
        ("JSON 後兩個物件", "?base=0", json.dumps(new_list("trip-0001")) + "{}"),
        ("沒 base", "", new_list("trip-0001")),
        ("base=-1", "?base=-1", new_list("trip-0001")),
        ("base=abc", "?base=abc", new_list("trip-0001")),
        ("base=1e3", "?base=1e3", new_list("trip-0001")),
        ("base 有空白", "?base=%201", new_list("trip-0001")),
        ("base 超過上限", "?base=10000000000000", new_list("trip-0001")),
        ("base 超過 int64", "?base=99999999999999999999", new_list("trip-0001")),
        ("base 數千位數", "?base=" + "9" * 5000, new_list("trip-0001")),
        ("base 重複取第一個", "?base=0&base=5", new_list("trip-0404")),
        ("id 不一致", "?base=0", new_list("trip-0002")),
        ("名稱空白", "?base=0", new_list("trip-0001", name="   ")),
        ("名稱 41 字", "?base=0", new_list("trip-0001", name="長" * 41)),
        ("名稱 40 字含 emoji", "?base=0", new_list("trip-0005", name="😀" * 40)),
        ("名稱含 NUL", "?base=0", new_list("trip-0001", name="a\x00b")),
        ("名稱含 DEL", "?base=0", new_list("trip-0001", name="a\x7fb")),
        ("名稱含 C1", "?base=0", new_list("trip-0001", name="a\x85b")),
        ("名稱含 RLO", "?base=0", new_list("trip-0001", name="\u202eevil")),
        ("名稱含 FSI", "?base=0", new_list("trip-0001", name="a\u2068b")),
        ("名稱 41 字含控制字元", "?base=0", new_list("trip-0001", name="長" * 40 + "\x01")),
        ("名稱頭尾換行可去掉", "?base=0", new_list("trip-0012", name="\n東京\t")),
        ("自訂名稱含控制字元", "?base=0", new_list("trip-0001", custom=[{"id": "cust-0001", "name": "相\u2066機", "bag": "carryon", "categoryId": 6}])),
        ("類型錯", "?base=0", new_list("trip-0001", type="space")),
        ("日期斜線", "?base=0", new_list("trip-0001", startDate="2027/01/20")),
        ("日期 2/29 非閏年", "?base=0", new_list("trip-0001", startDate="2027-02-29")),
        ("日期單位數月", "?base=0", new_list("trip-0001", startDate="2027-1-20")),
        ("createdAt 0", "?base=0", new_list("trip-0001", createdAt=0)),
        ("updatedAt 超上限", "?base=0", new_list("trip-0001", updatedAt=10000000000000)),
        ("updatedAt int64 最大", "?base=0", new_list("trip-0001", updatedAt=9223372036854775807)),
        ("createdAt 小數", "?base=0", '{"id":"trip-0001","createdAt":1.5}'),
        ("createdAt 字串", "?base=0", '{"id":"trip-0001","createdAt":"1"}'),
        ("packs 字串", "?base=0", new_list("trip-0001", packs="x")),
        ("packs 0", "?base=0", new_list("trip-0001", packs=[0])),
        ("packs 21 個", "?base=0", new_list("trip-0001", packs=list(range(1, 22)))),
        ("勾選 key 錯", "?base=0", new_list("trip-0001", checks={"x:1": True})),
        ("勾選 1001 個", "?base=0", new_list("trip-0001", checks={f"i:{i}": True for i in range(1, 1002)})),
        ("勾選值 null", "?base=0", new_list("trip-0006", checks={"i:1": None})),
        ("自訂 bag 錯", "?base=0", new_list("trip-0001", custom=[{"id": "cust-0001", "name": "相機", "bag": "domestic", "categoryId": 1}])),
        ("自訂 id 重複", "?base=0", new_list("trip-0001", custom=[{"id": "cust-0001", "name": "a", "bag": "carryon", "categoryId": 1}] * 2)),
        ("自訂分類 0", "?base=0", new_list("trip-0001", custom=[{"id": "cust-0001", "name": "a", "bag": "carryon", "categoryId": 0}])),
        ("自訂 null 元素", "?base=0", new_list("trip-0001", custom=[None])),
        ("欄位不分大小寫", "?base=0", '{"ID":"trip-0007","NAME":"大寫","Type":"domestic","CREATEDAT":1,"updatedat":2,"name":null}'),
        ("同名欄位取最後", "?base=0", '{"id":"trip-0001","id":"trip-0008","name":"a","name":"b","type":"domestic","createdAt":1,"updatedAt":1}'),
        ("HTML 字元跳脫", "?base=0", new_list("trip-0009", name="<b>& </b>")),
        ("落單 surrogate", "?base=0", '{"id":"trip-0010","name":"\\ud800A","type":"domestic","createdAt":1,"updatedAt":1}'),
        ("不合法 UTF-8", "?base=0", b'{"id":"trip-0011","name":"\xe6\x97x\xff","type":"domestic","createdAt":1,"updatedAt":1}'),
        ("413 名稱太長", "?base=0", new_list("trip-0001", name="a" * (70 << 10))),
        ("413 後面空白太長", "?base=0", json.dumps(new_list("trip-0001")) + " " * (70 << 10)),
        ("上限內語法錯", "?base=0", "{not json" + " " * (70 << 10)),
        ("未知欄位 1100 層巢狀", "?base=0", json.dumps(new_list("trip-0013"), separators=(",", ":"))[:-1] + ',"ignored":' + "[" * 1100 + "]" * 1100 + "}"),
        ("未知欄位 9999 層巢狀", "?base=0", json.dumps(new_list("trip-0014"), separators=(",", ":"))[:-1] + ',"ignored":' + "[" * 9999 + "]" * 9999 + "}"),
        ("超過 10000 層巢狀", "?base=0", json.dumps(new_list("trip-0001"), separators=(",", ":"))[:-1] + ',"ignored":' + "[" * 10000 + "]" * 10000 + "}"),
    ]
    for i, (name, query, body) in enumerate(bad):
        if i in (25, 50):
            pause(6)
        lid = list_id_of(body)
        c.do("異常：" + name, "PUT", f"/api/me/lists/{lid}{query}", alice, body)
    c.do("異常：id 格式錯", "PUT", "/api/me/lists/bad!id?base=0", alice, new_list("trip-0001"))
    c.do("異常：id 太短", "PUT", "/api/me/lists/short?base=0", alice, new_list("short"))
    c.do("異常後的 lists", "GET", "/api/me/lists", alice)

    # ---- 額度（carol）----
    def customs(lid: str, a: int, b: int) -> dict[str, Any]:
        return new_list(lid, custom=[{"id": f"cust-{i:04d}", "name": f"物品{i}", "bag": "carryon", "categoryId": 6} for i in range(a, b)])

    c.do("額度 20", "PUT", "/api/me/lists/trip-0001?base=0", carol, customs("trip-0001", 0, 20))
    c.do("額度 +5 剛好 25", "PUT", "/api/me/lists/trip-0002?base=0", carol, customs("trip-0002", 15, 25))
    c.do("額度第 26 種", "PUT", "/api/me/lists/trip-0003?base=0", carol, customs("trip-0003", 25, 26))
    c.do("額度同名不耗", "PUT", "/api/me/lists/trip-0003?base=0", carol, customs("trip-0003", 0, 3))
    c.do("額度大小寫同名", "PUT", "/api/me/lists/trip-0004?base=0", carol,
         new_list("trip-0004", custom=[{"id": "cust-0001", "name": " 物品1 ", "bag": "carryon", "categoryId": 6}]))

    # ---- 同源檢查 ----
    c.do("跨站 Origin", "DELETE", "/api/me/lists/trip-0404", alice, headers={"Origin": "https://evil.example"})
    c.do("Sec-Fetch-Site cross-site", "DELETE", "/api/me/lists/trip-0404", alice, headers={"Sec-Fetch-Site": "cross-site"})
    c.do("Origin null", "DELETE", "/api/me/lists/trip-0404", alice, headers={"Origin": "null"})
    c.do("Origin 埠號不是數字", "DELETE", "/api/me/lists/trip-0404", alice, headers={"Origin": "http://x:abc"})
    c.do("同源 Origin", "DELETE", "/api/me/lists/trip-0404", alice, headers={"Origin": c.origin})
    c.do("跨站打不存在的路徑", "POST", "/api/nope", headers={"Origin": "https://evil.example"})
    c.do("跨站 GET 放行", "GET", "/api/catalog", headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})

    # ---- 刪除與登出 ----
    c.do("刪除", "DELETE", "/api/me/lists/trip-0001", alice)
    c.do("再刪一次（冪等）", "DELETE", "/api/me/lists/trip-0001", alice)
    c.do("刪除後 PUT 410", "PUT", "/api/me/lists/trip-0001?base=0", alice, new_list("trip-0001"))
    c.do("刪除後 GET 404", "GET", "/api/me/lists/trip-0001", alice)
    c.do("登出", "POST", "/api/auth/logout", alice)
    c.do("登出後 me", "GET", "/api/me", alice)
    c.do("登出後 logout", "POST", "/api/auth/logout", alice)

    # ---- 登入異常（先等權杖補滿）----
    pause(8)
    login_bad: list[tuple[str, Any]] = [
        ("帳號不存在", {"handle": "mallory"}),
        ("handle 空", {"handle": ""}),
        ("handle 空白", {"handle": "   "}),
        ("handle 33 字", {"handle": "a" * 33}),
        ("handle 數字", {"handle": 1}),
        ("不是 JSON", "{bad"),
        ("空 body", ""),
        ("null", "null"),
        ("陣列", "[]"),
        ("欄位大寫", {"HANDLE": "alice"}),
    ]
    for name, body in login_bad:
        login("登入：" + name, body)
    pause(8)
    login_bad2: list[tuple[str, Any]] = [
        ("後面有多餘內容", '{"handle":"alice"} trailing'),
        ("後面只有空白", '{"handle":"bob"}  \n'),
        ("前後空白", {"handle": "  carol　"}),
        ("控制字元 1C", {"handle": "\x1calice"}),
        ("413", '{"handle":"' + "a" * (70 << 10) + '"}'),
        ("未知欄位 1100 層巢狀", '{"handle":"alice","ignored":' + "[" * 1100 + "]" * 1100 + "}"),
        ("超過 10000 層巢狀", '{"handle":"alice","ignored":' + "[" * 10000 + "]" * 10000 + "}"),
    ]
    for name, body in login_bad2:
        login("登入：" + name, body)

    # ---- 限流 ----
    last: dict[str, Any] = {}
    for _ in range(12):
        last = c.do("(登入限流中間)", "POST", "/api/auth/dev-login", body={"handle": "alice"})
    c.records = [r for r in c.records if r[0] != "(登入限流中間)"]
    c.note("登入限流：第 12 次", last)
    status, _, raw = c.raw("POST", "/api/auth/dev-login", body={"handle": "alice"}, headers={"X-Forwarded-For": "203.0.113.7"})
    c.note("登入限流：偽造 X-Forwarded-For 仍被擋", [status, raw.decode()])

    pause(7)
    codes = []
    for _ in range(35):
        status, _, raw = c.raw("DELETE", "/api/me/lists/trip-0404", bob)
        codes.append(status)
    c.note("寫入限流：前 30 次都 200", codes[:30])
    c.note("寫入限流：第 35 次", [codes[-1], raw.decode()])


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    a, b = Client(sys.argv[1]), Client(sys.argv[2])
    for cl in (a, b):
        print(f"跑 {cl.origin} …", flush=True)
        scenario(cl, time.sleep)
    diffs = 0
    for (name, ra), (nb, rb) in zip(a.records, b.records, strict=True):
        assert name == nb
        if ra != rb:
            diffs += 1
            print(f"DIFF  {name}")
            for k in sorted(set(ra) | set(rb)) if isinstance(ra, dict) and isinstance(rb, dict) else ["value"]:
                va, vb = (ra.get(k), rb.get(k)) if isinstance(ra, dict) else (ra, rb)
                if va != vb:
                    print(f"      {k}:\n        A={str(va)[:300]}\n        B={str(vb)[:300]}")
    print(f"共 {len(a.records)} 個比對項目，{diffs} 個差異")
    return 1 if diffs else 0


if __name__ == "__main__":
    sys.exit(main())
