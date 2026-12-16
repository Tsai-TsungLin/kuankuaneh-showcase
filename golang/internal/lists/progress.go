package lists

import "strconv"

// CatalogItem 是計算進度需要的公版物品資訊。PackID 為 0 表示基本物品（不屬於任何專區）。
type CatalogItem struct {
	ID     int64
	Bag    string
	PackID int64
}

// BagProgress 是單一行李位置的打包進度。
type BagProgress struct {
	Bag     string `json:"bag"`
	Checked int    `json:"checked"`
	Total   int    `json:"total"`
	Percent int    `json:"percent"`
}

// Progress 是整份清單的打包進度。
type Progress struct {
	ListID   string        `json:"listId"`
	Bags     []BagProgress `json:"bags"`
	Complete bool          `json:"complete"`
}

// ComputeProgress 算出每個行李位置勾了幾項、共幾項。
//
// 規則：
//   - 一個行李位置的物品 = 該位置的基本物品 + 清單加入、而且使用者「現在仍可使用」的專區物品 + 該位置的自訂物品
//   - usablePacks 由呼叫端依擁有權決定；清單裡有但已經不能用的專區（例如退款）不算進分母
//   - 國內只有一個行李位置；國外要隨身與托運「都」勾完才算完成
//   - 百分比無條件捨去，避免 99.6% 顯示成 100% 但其實還沒完成
func ComputeProgress(l List, items []CatalogItem, usablePacks map[int64]bool) Progress {
	inList := map[int64]bool{}
	for _, p := range l.Packs {
		if usablePacks[p] {
			inList[p] = true
		}
	}
	type acc struct{ checked, total int }
	per := map[string]*acc{}
	bags := BagsOf(l.Type)
	for _, b := range bags {
		per[b] = &acc{}
	}
	for _, it := range items {
		a := per[it.Bag]
		if a == nil || (it.PackID != 0 && !inList[it.PackID]) {
			continue
		}
		a.total++
		if l.Checks["i:"+strconv.FormatInt(it.ID, 10)] {
			a.checked++
		}
	}
	for _, c := range l.Custom {
		a := per[c.Bag]
		if a == nil {
			continue
		}
		a.total++
		if l.Checks["c:"+c.ID] {
			a.checked++
		}
	}
	out := Progress{ListID: l.ID, Bags: make([]BagProgress, 0, len(bags)), Complete: true}
	for _, b := range bags {
		a := per[b]
		pct := 0
		if a.total > 0 {
			pct = a.checked * 100 / a.total
		}
		if a.total == 0 || a.checked < a.total {
			out.Complete = false
		}
		out.Bags = append(out.Bags, BagProgress{Bag: b, Checked: a.checked, Total: a.total, Percent: pct})
	}
	return out
}
