"""打包進度計算。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.domain.lists import TripList, bags_of


@dataclass(frozen=True)
class CatalogItem:
    """計算進度需要的公版物品資訊。pack_id 為 0 表示基本物品（不屬於任何專區）。"""

    id: int
    bag: str
    pack_id: int = 0


def compute_progress(l: TripList, items: list[CatalogItem], usable_packs: set[int]) -> dict[str, Any]:
    """算出每個行李位置勾了幾項、共幾項。

    規則：
      - 一個行李位置的物品 = 該位置的基本物品 + 清單加入、而且使用者「現在仍可使用」的專區物品 + 該位置的自訂物品
      - usable_packs 由呼叫端依擁有權決定；清單裡有但已經不能用的專區（例如退款）不算進分母
      - 國內只有一個行李位置；國外要隨身與托運「都」勾完才算完成
      - 百分比無條件捨去，避免 99.6% 顯示成 100% 但其實還沒完成
    """
    in_list = {p for p in l.packs or [] if p in usable_packs}
    checks = l.checks or {}
    bags = bags_of(l.type)
    per = {b: [0, 0] for b in bags}  # [已勾, 總數]
    for it in items:
        acc = per.get(it.bag)
        if acc is None or (it.pack_id != 0 and it.pack_id not in in_list):
            continue
        acc[1] += 1
        if checks.get(f"i:{it.id}"):
            acc[0] += 1
    for c in l.custom or []:
        acc = per.get(c.bag)
        if acc is None:
            continue
        acc[1] += 1
        if checks.get(f"c:{c.id}"):
            acc[0] += 1

    out_bags = []
    complete = True
    for b in bags:
        checked, total = per[b]
        if total == 0 or checked < total:
            complete = False
        out_bags.append({"bag": b, "checked": checked, "total": total, "percent": checked * 100 // total if total else 0})
    return {"listId": l.id, "bags": out_bags, "complete": complete}
