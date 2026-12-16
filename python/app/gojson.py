"""與 Go encoding/json 行為一致的 JSON 讀寫。

Go 版用 json.Decoder 讀 body、json.Encoder 寫回應，有幾個和 Python json 不同的地方，
這裡逐一照做，兩版才會對同一個請求回同樣的結果：

- 第一個 JSON 值後面只能有空白，還接著其他內容算格式錯誤。
- body 上限 64KB：讀到上限還沒讀完（值沒結束，或值後面的空白、多餘內容超過上限）就回 413；
  在上限內就能判定的語法錯誤仍回 400。
- 物件的欄位名稱不分大小寫，同名欄位以最後一個為準；未知欄位略過。
- 型別不符（例如數字欄位收到字串、整數欄位收到小數）一律算格式錯誤。
- null 對字串、數字欄位是「不變更」，對陣列、物件欄位是「清成 null」。
- 不合法的 UTF-8 位元組逐一換成 U+FFFD，落單的 surrogate 跳脫也換成 U+FFFD。
- 輸出時 < > & 與 U+2028、U+2029 會跳脫，Encoder 輸出結尾有換行，map 的 key 依字典序排列。
"""

from __future__ import annotations

import codecs
import json
import re
from typing import Any

MAX_DEPTH = 10000  # Go 掃描器的巢狀深度上限


class BadFormat(Exception):
    """語法錯誤或型別不符：對應 Go 版的 400「格式錯誤」。"""


class TooLarge(Exception):
    """超過 body 上限：對應 Go 版的 413「內容太大」。"""


class JsonObject(list):
    """JSON 物件解析後的 (key, value) 清單，保留順序與重複的 key。"""


class Num:
    """尚未轉型的 JSON 數字：Go 依目標欄位型別決定能不能轉，所以先保留原文。"""

    __slots__ = ("raw", "is_int")

    def __init__(self, raw: str, is_int: bool) -> None:
        self.raw = raw
        self.is_int = is_int


# 每個不合法位元組各換一個 U+FFFD，與 Go 的 utf8.DecodeRune 一次吃一個 byte 相同。
codecs.register_error("gojson", lambda e: ("�", e.start + 1))

_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


def clean_str(s: str) -> str:
    """把落單的 surrogate 換成 U+FFFD（Go 解 \\ud800 這類跳脫時的做法）。"""
    return _LONE_SURROGATE.sub("�", s)


# ---------- 掃描：找出第一個值在哪裡結束 ----------


class _Incomplete(Exception):
    pass


_WS = b" \t\r\n"
_HEX = b"0123456789abcdefABCDEF"
_DIGITS = b"0123456789"


def _skip_ws(b: bytes, i: int) -> int:
    n = len(b)
    while i < n and b[i] in _WS:
        i += 1
    return i


def _scan_string(b: bytes, i: int) -> int:
    n = len(b)
    j = i + 1
    while True:
        if j >= n:
            raise _Incomplete
        c = b[j]
        if c == 0x22:  # "
            return j + 1
        if c == 0x5C:  # \
            if j + 1 >= n:
                raise _Incomplete
            e = b[j + 1]
            if e in b'"\\/bfnrt':
                j += 2
            elif e == 0x75:  # u
                for k in range(j + 2, j + 6):
                    if k >= n:
                        raise _Incomplete
                    if b[k] not in _HEX:
                        raise BadFormat
                j += 6
            else:
                raise BadFormat
        elif c < 0x20:
            raise BadFormat
        else:
            j += 1


def _scan_number(b: bytes, i: int, top_at_eof: bool) -> int:
    """數字語法同 Go：-?(0|[1-9][0-9]*)(.[0-9]+)?([eE][+-]?[0-9]+)?。"""
    n = len(b)

    def need(j: int) -> int:
        if j >= n:
            raise _Incomplete
        return b[j]

    j = i
    if b[j] == 0x2D:  # -
        j += 1
    c = need(j)
    if c == 0x30:
        j += 1
    elif c in b"123456789":
        while j < n and b[j] in _DIGITS:
            j += 1
    else:
        raise BadFormat
    if j < n and b[j] == 0x2E:  # .
        j += 1
        if need(j) not in _DIGITS:
            raise BadFormat
        while j < n and b[j] in _DIGITS:
            j += 1
    if j < n and b[j] in b"eE":
        j += 1
        if need(j) in b"+-":
            j += 1
        if need(j) not in _DIGITS:
            raise BadFormat
        while j < n and b[j] in _DIGITS:
            j += 1
    # 數字要看到下一個字元才知道結束；資料到底了而且 body 也真的結束才算完整
    if j >= n and not top_at_eof:
        raise _Incomplete
    return j


def _scan_literal(b: bytes, i: int) -> int:
    word = {0x74: b"true", 0x66: b"false", 0x6E: b"null"}[b[i]]
    for k, w in enumerate(word):
        if i + k >= len(b):
            raise _Incomplete
        if b[i + k] != w:
            raise BadFormat
    return i + len(word)


def _first_value_end(b: bytes, at_eof: bool) -> int:
    """回傳第一個 JSON 值結束的位置。語法錯誤丟 BadFormat；資料不夠丟 _Incomplete。"""
    stack: list[int] = []  # 0x7B 物件、0x5B 陣列
    state = "value"
    i = 0
    n = len(b)
    while True:
        i = _skip_ws(b, i)
        if i >= n:
            raise _Incomplete
        c = b[i]
        closed = False
        if state in ("value", "value_or_end"):
            if state == "value_or_end" and c == 0x5D:
                stack.pop()
                i += 1
                closed = True
            elif c in (0x7B, 0x5B):
                stack.append(c)
                if len(stack) > MAX_DEPTH:
                    raise BadFormat
                i += 1
                state = "key_or_end" if c == 0x7B else "value_or_end"
                continue
            elif c == 0x22:
                i = _scan_string(b, i)
            elif c == 0x2D or c in _DIGITS:
                i = _scan_number(b, i, at_eof and not stack)
            elif c in (0x74, 0x66, 0x6E):
                i = _scan_literal(b, i)
            else:
                raise BadFormat
            closed = True
        elif state in ("key_or_end", "key"):
            if state == "key_or_end" and c == 0x7D:
                stack.pop()
                i += 1
                closed = True
            elif c == 0x22:
                i = _scan_string(b, i)
                state = "colon"
                continue
            else:
                raise BadFormat
        elif state == "colon":
            if c != 0x3A:
                raise BadFormat
            i += 1
            state = "value"
            continue
        else:  # comma_or_end
            top = stack[-1]
            if c == 0x2C:
                i += 1
                state = "key" if top == 0x7B else "value"
                continue
            if (c == 0x7D and top == 0x7B) or (c == 0x5D and top == 0x5B):
                stack.pop()
                i += 1
                closed = True
            else:
                raise BadFormat
        if closed:
            if not stack:
                return i
            state = "comma_or_end"


def _check_trailing(data: bytes, end: int, truncated: bool) -> None:
    """同 Go 版 Decode 之後再讀一個 Token：只剩空白才算成功。"""
    rest = _skip_ws(data, end)
    if rest >= len(data):
        if truncated:
            raise TooLarge  # 空白一路延伸到上限之外
        return
    # 多餘內容是字串、數字或字面值時 Go 會試著讀完它：讀到上限還沒結束就是 413，其餘都是 400
    if truncated and data[rest] not in b"{[":
        try:
            _first_value_end(data[rest:], at_eof=False)
        except _Incomplete:
            raise TooLarge from None
        except BadFormat:
            pass
    raise BadFormat


_NUM_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?")
_WS_RE = re.compile(r"[ \t\r\n]*")
_LITERALS = {"t": ("true", True), "f": ("false", False), "n": ("null", None)}


def _parse_validated(s: str) -> Any:
    """把已經通過 _first_value_end 檢查的單一 JSON 值轉成 Python 物件。

    用迴圈加堆疊而不是 json.loads：json.loads 是遞迴的，巢狀到幾千層（Python 版本與執行緒堆疊大小不同，
    門檻也不同）會丟 RecursionError 變成 500；Go 的上限是 10000 層，這裡要能完整吃下同樣深度。
    物件解析成 JsonObject、數字解析成 Num；語法已經驗過，這裡不再檢查。
    """
    scanstring = json.decoder.scanstring  # type: ignore[attr-defined]
    ws = _WS_RE.match
    stack: list[tuple[list[Any], str]] = []  # (容器, 物件裡下一個值的 key)

    def read_key(i: int) -> tuple[str, int]:
        key, i = scanstring(s, i + 1)  # i 指向開頭的引號
        i = ws(s, i).end() + 1  # 冒號
        return key, ws(s, i).end()

    i = ws(s, 0).end()
    while True:
        c = s[i]
        value: Any
        if c == "{" or c == "[":
            cont: list[Any] = JsonObject() if c == "{" else []
            i = ws(s, i + 1).end()
            if s[i] in "}]":
                value, i = cont, i + 1
            else:
                key = ""
                if c == "{":
                    key, i = read_key(i)
                stack.append((cont, key))
                continue
        elif c == '"':
            value, i = scanstring(s, i + 1)
        elif c in _LITERALS:
            word, value = _LITERALS[c]
            i += len(word)
        else:
            m = _NUM_RE.match(s, i)
            assert m is not None
            value, i = Num(m.group(0), m.group(1) is None and m.group(2) is None), m.end()
        # 把值放進上一層容器；容器結束就把容器當成值往上一層放
        while True:
            if not stack:
                return value
            cont, key = stack[-1]
            cont.append((key, value) if isinstance(cont, JsonObject) else value)
            i = ws(s, i).end()
            if s[i] == ",":
                i = ws(s, i + 1).end()
                if isinstance(cont, JsonObject):
                    key, i = read_key(i)
                    stack[-1] = (cont, key)
                break
            stack.pop()
            value, i = cont, i + 1


def read_first_value(data: bytes, truncated: bool) -> Any:
    """解析 body 的第一個 JSON 值。

    data 是 body 的前 64KB；truncated 表示 body 實際上更長。
    物件解析成 JsonObject、數字解析成 Num，型別要等對到欄位時再判斷。
    """
    try:
        end = _first_value_end(data, at_eof=not truncated)
    except _Incomplete:
        raise (TooLarge if truncated else BadFormat) from None
    _check_trailing(data, end, truncated)
    return _parse_validated(data[:end].decode("utf-8", "gojson"))


# ---------- 依欄位型別取值（對應 Go 的 Unmarshal 規則） ----------

# Go 比對欄位名稱時用 Unicode simple folding；會折成 ASCII 字母的非 ASCII 字元只有這兩個。
_FOLD_SPECIAL = {"ſ": "S", "K": "K"}


def fold_key(key: str) -> str:
    return "".join(_FOLD_SPECIAL.get(c, c.upper() if c.isascii() else c) for c in key)


INT64_MIN, INT64_MAX = -(1 << 63), (1 << 63) - 1


def as_str(cur: str, v: Any) -> str:
    if v is None:
        return cur
    if not isinstance(v, str):
        raise BadFormat
    return clean_str(v)


def as_int64(cur: int, v: Any) -> int:
    if v is None:
        return cur
    if not isinstance(v, Num) or not v.is_int:
        raise BadFormat
    # JSON 整數沒有前導零，超過 19 位數一定超出 int64
    if len(v.raw.lstrip("-")) > 19:
        raise BadFormat
    n = int(v.raw)
    if not INT64_MIN <= n <= INT64_MAX:
        raise BadFormat
    return n


def as_bool(v: Any) -> bool:
    if v is None:
        return False
    if not isinstance(v, bool):
        raise BadFormat
    return v


def as_int64_slice(cur: list[int] | None, v: Any) -> list[int] | None:
    if v is None:
        return None
    if not isinstance(v, list) or isinstance(v, JsonObject):
        raise BadFormat
    old = cur or []
    return [as_int64(old[i] if i < len(old) else 0, e) for i, e in enumerate(v)]


def as_bool_map(cur: dict[str, bool] | None, v: Any) -> dict[str, bool] | None:
    if v is None:
        return None
    if not isinstance(v, JsonObject):
        raise BadFormat
    m = cur if cur is not None else {}
    for k, e in v:
        m[clean_str(k)] = as_bool(e)
    return m


def decode_fields(obj: Any, v: Any, fields: dict[str, tuple[str, Any]]) -> Any:
    """把 JSON 物件的欄位寫進 obj。fields：折疊後的 JSON 名稱 → (屬性名, 轉換函式)。"""
    if v is None:
        return obj
    if not isinstance(v, JsonObject):
        raise BadFormat
    for k, e in v:
        f = fields.get(fold_key(k))
        if f is None:
            continue
        attr, conv = f
        setattr(obj, attr, conv(getattr(obj, attr), e))
    return obj


# ---------- 輸出 ----------

_GO_ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026", " ": "\\u2028", " ": "\\u2029"}
_GO_ESCAPE_RE = re.compile("[<>&  ]")


def marshal(v: Any) -> str:
    """同 Go 的 json.Marshal：緊湊格式、非 ASCII 原樣輸出、HTML 字元跳脫。"""
    s = json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    # 這幾個字元只會出現在字串內容裡，直接替換不會動到結構
    return _GO_ESCAPE_RE.sub(lambda m: _GO_ESCAPES[m.group(0)], s)


def sorted_map(d: dict[str, Any]) -> dict[str, Any]:
    """Go 輸出 map 時 key 依字典序排列；struct 則依欄位宣告順序，所以只有 map 要排。"""
    return {k: d[k] for k in sorted(d)}
