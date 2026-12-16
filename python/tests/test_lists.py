"""領域層測試，對應 Go 版 internal/lists/lists_test.go，另補 Go JSON 相容層的邊界。"""

from __future__ import annotations

import pytest

from app import gojson
from app.domain import lists
from app.domain.lists import BAG_CARRYON, BAG_CHECKED, BAG_DOMESTIC, Custom, TripList, UserError
from app.domain.progress import CatalogItem, compute_progress


def _set(n: int, prefix: str) -> set[str]:
    return {prefix + chr(ord("a") + i) for i in range(n)}


@pytest.mark.parametrize(
    ("others", "before", "after", "want_err"),
    [
        pytest.param(_set(20, "x"), set(), _set(5, "y"), False, id="剛好 25 種"),
        pytest.param(_set(20, "x"), set(), _set(6, "y"), True, id="第 26 種"),
        pytest.param(_set(25, "x"), set(), _set(25, "x"), False, id="同名不耗額度"),
        pytest.param(_set(25, "x"), _set(5, "y"), _set(3, "y"), False, id="原本就超過、刪東西不擋"),
        pytest.param(_set(25, "x"), _set(3, "y"), _set(4, "y"), True, id="原本就超過、再加一種要擋"),
    ],
)
def test_check_quota(others: set[str], before: set[str], after: set[str], want_err: bool) -> None:
    if want_err:
        with pytest.raises(UserError):
            lists.check_quota(others, before, after)
    else:
        lists.check_quota(others, before, after)


def test_compute_progress() -> None:
    items = [
        CatalogItem(1, BAG_DOMESTIC),
        CatalogItem(2, BAG_DOMESTIC),
        CatalogItem(3, BAG_DOMESTIC, 7),  # 專區物品
        CatalogItem(4, BAG_CARRYON),
        CatalogItem(5, BAG_CHECKED),
    ]
    dom = TripList(id="list-0001", type=lists.TYPE_DOMESTIC, packs=[7], checks={"i:1": True, "i:2": True, "i:3": True})

    p = compute_progress(dom, items, {7})
    assert p["complete"] and p["bags"][0]["total"] == 3, f"專區可用時應該 3/3 完成：{p}"
    # 專區不能用了（例如退款）：不算進分母，剩下的也全勾了
    p = compute_progress(dom, items, set())
    assert p["complete"] and p["bags"][0]["total"] == 2, f"專區不能用時應該 2/2：{p}"

    intl = TripList(
        id="list-0002",
        type=lists.TYPE_INTERNATIONAL,
        checks={"i:4": True},
        custom=[Custom(id="cust-0001", name="相機", bag=BAG_CHECKED, category_id=1)],
    )
    p = compute_progress(intl, items, set())
    b = p["bags"]
    assert b[0]["bag"] == BAG_CARRYON and b[0]["percent"] == 100 and b[1]["total"] == 2 and not p["complete"], (
        f"國外要兩個行李位置都完成才算完成：{p}"
    )


def _parse(raw: bytes, truncated: bool = False) -> TripList:
    return lists.from_json(gojson.read_first_value(raw, truncated))


def test_json_matches_go_decoder() -> None:
    """與 Go encoding/json 一致的地方：欄位不分大小寫、同名取最後一個、null 不覆寫字串、後面只能接空白。"""
    l = _parse('{"ID":"trip-0001","Name":"a","name":null,"ſtartDate":"2027-01-20"} \n'.encode())
    assert (l.id, l.name, l.start_date) == ("trip-0001", "a", "2027-01-20")
    for bad in (b'{"id":"a"} trailing', b'{"id":"a"}{}', b"[]", b'{"createdAt":1.5}', b'{"createdAt":"1"}', b'{"packs":{}}', b'{"createdAt":9223372036854775808}'):
        with pytest.raises(gojson.BadFormat):
            _parse(bad)
    assert _parse(b"null") == TripList()


def test_body_limit_like_go() -> None:
    """讀到上限還沒讀完就算太大（包含值後面的空白超過上限）；上限內就能判定的語法錯誤仍是格式錯誤。"""
    with pytest.raises(gojson.TooLarge):
        _parse(b'{"id":"trip-0001"}' + b" " * 46, truncated=True)
    with pytest.raises(gojson.BadFormat):
        _parse(b'{"id":"trip-0001"} x' + b" " * 46, truncated=True)
    with pytest.raises(gojson.TooLarge):
        _parse(b'{"name":"' + b"a" * 100, truncated=True)
    with pytest.raises(gojson.BadFormat):
        _parse(b"{not json" + b" " * 100, truncated=True)


def test_output_escaping_like_go() -> None:
    assert gojson.marshal({"a": "<&> "}) == '{"a":"\\u003c\\u0026\\u003e\\u2028"}'


def test_invalid_utf8_replaced_per_byte() -> None:
    # Go 把每個不合法的 byte 各換成一個 U+FFFD；落單的 surrogate 跳脫也換掉
    assert _parse(b'{"name":"\xe6\x97x"}').name == "��x"
    assert _parse(b'{"name":"\\ud800A"}').name == "�A"


@pytest.mark.parametrize(
    ("date", "ok"),
    [("2024-02-29", True), ("0000-02-29", True), ("2027-02-29", False), ("2027-1-20", False), ("2027-01-20\n", False)],
)
def test_start_date_like_go(date: str, ok: bool) -> None:
    l = TripList(id="trip-0001", name="x", type="domestic", start_date=date, created_at=1, updated_at=1)
    if ok:
        lists.normalize(l)
    else:
        with pytest.raises(UserError, match="出發日期格式不正確"):
            lists.normalize(l)
