"""行李清單的資料形狀、驗證與正規化、自訂物品額度。

這一層不碰資料庫與 HTTP：輸入是解析好的 JSON 或物件，輸出是乾淨的資料或 UserError，方便單獨測試。
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from typing import Any

from app import gojson

MAX_BYTES = 64 << 10  # 一份清單 JSON 的上限
MAX_NAME = 40  # 清單與自訂物品名稱的字數上限（以字元計，不是 byte）
MAX_CUSTOM = 300  # 一份清單的自訂物品技術上限，擋灌爆的請求
MAX_CHECKS = 1000  # 勾選 key 的上限
MAX_PACKS = 20  # 一份清單最多加幾個專區
MAX_LISTS = 200  # 每個人最多幾份清單
# createdAt／updatedAt／base 的上限（epoch 毫秒，約西元 2286 年）。沒有上限的話，送一個接近 int64 最大值的版本，
# 下一次 +1 就溢位；也要小於 2^53，JS 用戶端讀版本號才不會失去精度。
MAX_TIME = 9_999_999_999_999
QUOTA = 25  # 每個人「自訂物品名稱」的種類上限，跨所有清單合併計算（同名只算一次）

TYPE_DOMESTIC = "domestic"
TYPE_INTERNATIONAL = "international"

BAG_DOMESTIC = "domestic"
BAG_CHECKED = "checked"
BAG_CARRYON = "carryon"


class UserError(Exception):
    """可以原樣顯示給使用者的驗證錯誤；其他錯誤一律不外露細節。"""

    def __init__(self, msg: str) -> None:
        super().__init__(msg)
        self.msg = msg


# 用 fullmatch 而不是 ^...$：Python 的 $ 會放過結尾的換行，Go 不會
_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_KEY_RE = re.compile(r"i:[1-9][0-9]{0,9}|c:[A-Za-z0-9_-]{8,64}")
_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")

# Go 的 strings.TrimSpace 認定的空白（unicode.IsSpace）。Python 的 strip() 還會多去掉 U+001C～U+001F。
_GO_SPACE = (
    "\t\n\v\f\r \u0085         "
    "        　"
)


def trim_space(s: str) -> str:
    return s.strip(_GO_SPACE)


def valid_id(s: str) -> bool:
    """檢查清單與自訂物品 id 的格式。"""
    return _ID_RE.fullmatch(s) is not None


@dataclass
class Custom:
    """使用者自己加的物品。"""

    id: str = ""
    name: str = ""
    bag: str = ""
    category_id: int = 0

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "bag": self.bag, "categoryId": self.category_id}


@dataclass
class TripList:
    """一份行李清單。checks 的 key：公版物品 i:<itemId>、自訂物品 c:<customId>。

    packs／checks／custom 為 None 對應 Go 的 nil（輸出 null），正規化後一定是空集合而不是 None。
    """

    id: str = ""
    name: str = ""
    type: str = ""
    start_date: str = ""
    packs: list[int] | None = None
    checks: dict[str, bool] | None = None
    custom: list[Custom] | None = None
    created_at: int = 0
    updated_at: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type,
            "startDate": self.start_date,
            "packs": self.packs,
            "checks": None if self.checks is None else gojson.sorted_map(self.checks),
            "custom": None if self.custom is None else [c.to_json() for c in self.custom],
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


def _custom_slice(cur: list[Custom] | None, v: Any) -> list[Custom] | None:
    # 與 Go 相同：重複出現的欄位會沿用既有元素再覆寫，而不是從零開始
    if v is None:
        return None
    if not isinstance(v, list) or isinstance(v, gojson.JsonObject):
        raise gojson.BadFormat
    old = cur or []
    return [gojson.decode_fields(old[i] if i < len(old) else Custom(), e, _CUSTOM_FIELDS) for i, e in enumerate(v)]


_CUSTOM_FIELDS = {
    "ID": ("id", gojson.as_str),
    "NAME": ("name", gojson.as_str),
    "BAG": ("bag", gojson.as_str),
    "CATEGORYID": ("category_id", gojson.as_int64),
}

LIST_FIELDS = {
    "ID": ("id", gojson.as_str),
    "NAME": ("name", gojson.as_str),
    "TYPE": ("type", gojson.as_str),
    "STARTDATE": ("start_date", gojson.as_str),
    "PACKS": ("packs", gojson.as_int64_slice),
    "CHECKS": ("checks", gojson.as_bool_map),
    "CUSTOM": ("custom", _custom_slice),
    "CREATEDAT": ("created_at", gojson.as_int64),
    "UPDATEDAT": ("updated_at", gojson.as_int64),
}


def from_json(v: Any) -> TripList:
    """把解析好的 JSON 值轉成 TripList；型別不符丟 gojson.BadFormat。"""
    return gojson.decode_fields(TripList(), v, LIST_FIELDS)


def bags_of(list_type: str) -> list[str]:
    """這種旅行會用到的行李位置，國外固定隨身在前、托運在後。"""
    if list_type == TYPE_DOMESTIC:
        return [BAG_DOMESTIC]
    return [BAG_CARRYON, BAG_CHECKED]


# 名稱不允許的字元：C0／C1 控制字元、DEL，以及會改變文字顯示方向的雙向控制字元（可以讓名稱看起來像別的字）
_BAD_NAME_CHAR = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _clean_name(s: str) -> str:
    s = trim_space(s)
    if s == "":
        raise UserError("名稱不能空白")
    if _BAD_NAME_CHAR.search(s):
        raise UserError("名稱含有不允許的字元")
    if len(s) > MAX_NAME:
        raise UserError("名稱最多 40 個字")
    return s


def _valid_date(s: str) -> bool:
    # 同 Go 的 time.Parse("2006-01-02")：固定位數、月份與日期要真的存在（西元 0 年也接受）
    m = _DATE_RE.fullmatch(s)
    if m is None:
        return False
    y, mo, d = (int(x) for x in m.groups())
    if not 1 <= mo <= 12 or d < 1:
        return False
    days = [31, 29 if calendar.isleap(y) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mo - 1]
    return d <= days


def normalize(l: TripList) -> None:
    """就地驗證並清理清單：去掉多餘空白、補空集合、丟掉值為 false 的勾選。"""
    if not valid_id(l.id):
        raise UserError("清單 id 不正確")
    l.name = _clean_name(l.name)
    if l.type not in (TYPE_DOMESTIC, TYPE_INTERNATIONAL):
        raise UserError("旅遊類型不正確")
    if l.start_date != "" and not _valid_date(l.start_date):
        raise UserError("出發日期格式不正確")
    if not (0 < l.created_at <= MAX_TIME and 0 < l.updated_at <= MAX_TIME):
        raise UserError("清單時間不正確")

    raw_packs = l.packs or []
    if len(raw_packs) > MAX_PACKS:
        raise UserError("專區太多")
    packs: list[int] = []
    for p in raw_packs:
        if p <= 0:
            raise UserError("專區不正確")
        if p not in packs:
            packs.append(p)
    l.packs = packs

    if l.custom is None:
        l.custom = []
    if len(l.custom) > MAX_CUSTOM:
        raise UserError("自訂物品最多 300 個")
    bags = bags_of(l.type)
    seen: set[str] = set()
    for c in l.custom:
        c.name = _clean_name(c.name)
        if not valid_id(c.id) or c.id in seen or c.bag not in bags or c.category_id <= 0:
            raise UserError("自訂物品內容不正確")
        seen.add(c.id)

    raw_checks = l.checks or {}
    if len(raw_checks) > MAX_CHECKS:
        raise UserError("勾選項目太多")
    checks: dict[str, bool] = {}
    for k, v in raw_checks.items():
        if _KEY_RE.fullmatch(k) is None:
            raise UserError("勾選項目不正確")
        if v:
            checks[k] = True
    l.checks = checks


def _go_lower(s: str) -> str:
    # 逐字轉小寫，與 Go 的 strings.ToLower 相同：Python 的 lower() 會把 İ 轉成兩個字元、把字尾 Σ 轉成 ς
    return "".join("i" if c == "İ" else c.lower() for c in s)


def norm_name(s: str) -> str:
    """額度計算用的名稱比對鍵：去頭尾空白、轉小寫，「Camera」與「camera 」算同一種。"""
    return _go_lower(trim_space(s))


def custom_names(l: TripList) -> set[str]:
    """清單裡自訂物品的名稱集合（norm_name 之後）。"""
    return {norm_name(c.name) for c in l.custom or []}


def check_quota(others: set[str], before: set[str], after: set[str]) -> None:
    """判斷寫入這份清單後，自訂物品名稱的種類是否超過額度。

    others 是同一個人其他清單的名稱聯集，before 是這份清單寫入前的名稱。
    只擋「種類變多而且超過上限」：已經在用的名稱不耗額度，原本就超過的人（例如額度下修）刪東西時不會被擋。
    """
    was, will = len(others | before), len(others | after)
    if will > QUOTA and will > was:
        raise UserError("自訂物品已達上限（每人 25 種）")
