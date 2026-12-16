// Package lists 驗證並正規化使用者送來的行李清單，以及計算打包進度。
// 這一層不碰資料庫與 HTTP：輸入是 bytes 或 struct，輸出是乾淨的資料或 UserError，方便單獨測試。
package lists

import (
	"regexp"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	MaxBytes  = 64 << 10 // 一份清單 JSON 的上限
	MaxName   = 40       // 清單與自訂物品名稱的字數上限（以字元計，不是 byte）
	MaxCustom = 300      // 一份清單的自訂物品技術上限，擋灌爆的請求
	MaxChecks = 1000     // 勾選 key 的上限
	MaxPacks  = 20       // 一份清單最多加幾個專區
	MaxLists  = 200      // 每個人最多幾份清單
	// MaxTime 是 createdAt／updatedAt／base 的上限（epoch 毫秒，約西元 2286 年）。
	// 沒有上限的話，送一個接近 int64 最大值的版本，下一次 +1 就溢位成負數，這份清單從此無法再更新；
	// 也要小於 2^53，JS 用戶端讀版本號才不會失去精度。
	MaxTime = 9_999_999_999_999
	// Quota 是每個人「自訂物品名稱」的種類上限，跨所有清單合併計算（同名只算一次）。
	Quota = 25

	TypeDomestic      = "domestic"
	TypeInternational = "international"

	BagDomestic = "domestic"
	BagChecked  = "checked"
	BagCarryOn  = "carryon"
)

// UserError 是可以原樣顯示給使用者的驗證錯誤；其他錯誤一律不外露細節。
type UserError string

func (e UserError) Error() string { return string(e) }

var (
	idRe  = regexp.MustCompile(`^[A-Za-z0-9_-]{8,64}$`)
	keyRe = regexp.MustCompile(`^(i:[1-9][0-9]{0,9}|c:[A-Za-z0-9_-]{8,64})$`)
)

// ValidID 檢查清單與自訂物品 id 的格式。
func ValidID(id string) bool { return idRe.MatchString(id) }

// Custom 是使用者自己加的物品。
type Custom struct {
	ID         string `json:"id"`
	Name       string `json:"name"`
	Bag        string `json:"bag"`
	CategoryID int64  `json:"categoryId"`
}

// List 是一份行李清單。checks 的 key：公版物品 i:<itemId>、自訂物品 c:<customId>。
type List struct {
	ID        string          `json:"id"`
	Name      string          `json:"name"`
	Type      string          `json:"type"`
	StartDate string          `json:"startDate"`
	Packs     []int64         `json:"packs"`
	Checks    map[string]bool `json:"checks"`
	Custom    []Custom        `json:"custom"`
	CreatedAt int64           `json:"createdAt"`
	UpdatedAt int64           `json:"updatedAt"`
}

// BagsOf 回傳這種旅行會用到的行李位置，國外固定隨身在前、托運在後。
func BagsOf(listType string) []string {
	if listType == TypeDomestic {
		return []string{BagDomestic}
	}
	return []string{BagCarryOn, BagChecked}
}

func bagFits(listType, bag string) bool {
	for _, b := range BagsOf(listType) {
		if b == bag {
			return true
		}
	}
	return false
}

// disallowedRune 擋控制字元與雙向覆寫字元：前者會弄亂畫面與 log，後者能讓顯示出來的文字順序跟實際內容不同。
func disallowedRune(r rune) bool {
	switch {
	case r <= 0x1F, r >= 0x7F && r <= 0x9F:
		return true
	case r >= 0x202A && r <= 0x202E, r >= 0x2066 && r <= 0x2069:
		return true
	}
	return false
}

func cleanName(s string) (string, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return "", UserError("名稱不能空白")
	}
	if strings.IndexFunc(s, disallowedRune) >= 0 {
		return "", UserError("名稱含有不允許的字元")
	}
	if utf8.RuneCountInString(s) > MaxName {
		return "", UserError("名稱最多 40 個字")
	}
	return s, nil
}

// Normalize 就地驗證並清理清單：去掉多餘空白、補空集合、丟掉值為 false 的勾選。
func Normalize(l *List) error {
	if !ValidID(l.ID) {
		return UserError("清單 id 不正確")
	}
	name, err := cleanName(l.Name)
	if err != nil {
		return err
	}
	l.Name = name
	if l.Type != TypeDomestic && l.Type != TypeInternational {
		return UserError("旅遊類型不正確")
	}
	if l.StartDate != "" {
		if _, err := time.Parse(time.DateOnly, l.StartDate); err != nil {
			return UserError("出發日期格式不正確")
		}
	}
	if l.CreatedAt <= 0 || l.UpdatedAt <= 0 || l.CreatedAt > MaxTime || l.UpdatedAt > MaxTime {
		return UserError("清單時間不正確")
	}
	if len(l.Packs) > MaxPacks {
		return UserError("專區太多")
	}
	packs := make([]int64, 0, len(l.Packs))
	seen := map[int64]bool{}
	for _, p := range l.Packs {
		if p <= 0 {
			return UserError("專區不正確")
		}
		if !seen[p] {
			seen[p] = true
			packs = append(packs, p)
		}
	}
	l.Packs = packs

	if len(l.Custom) > MaxCustom {
		return UserError("自訂物品最多 300 個")
	}
	if l.Custom == nil {
		l.Custom = []Custom{}
	}
	customIDs := map[string]bool{}
	for i := range l.Custom {
		c := &l.Custom[i]
		n, err := cleanName(c.Name)
		if err != nil {
			return err
		}
		c.Name = n
		if !ValidID(c.ID) || customIDs[c.ID] || !bagFits(l.Type, c.Bag) || c.CategoryID <= 0 {
			return UserError("自訂物品內容不正確")
		}
		customIDs[c.ID] = true
	}

	if len(l.Checks) > MaxChecks {
		return UserError("勾選項目太多")
	}
	checks := make(map[string]bool, len(l.Checks))
	for k, v := range l.Checks {
		if !keyRe.MatchString(k) {
			return UserError("勾選項目不正確")
		}
		if v {
			checks[k] = true
		}
	}
	l.Checks = checks
	return nil
}

// NormName 是額度計算用的名稱比對鍵：去頭尾空白、轉小寫，「Camera」與「camera 」算同一種。
func NormName(s string) string { return strings.ToLower(strings.TrimSpace(s)) }

// CustomNames 回傳清單裡自訂物品的名稱集合（NormName 之後）。
func CustomNames(l List) map[string]bool {
	m := make(map[string]bool, len(l.Custom))
	for _, c := range l.Custom {
		m[NormName(c.Name)] = true
	}
	return m
}

// CheckQuota 判斷寫入這份清單後，自訂物品名稱的種類是否超過額度。
// others 是同一個人其他清單的名稱聯集，before 是這份清單寫入前的名稱。
// 只擋「種類變多而且超過上限」：已經在用的名稱不耗額度，原本就超過的人（例如額度下修）刪東西時不會被擋。
func CheckQuota(others, before, after map[string]bool) error {
	union := func(a, b map[string]bool) int {
		n := len(a)
		for k := range b {
			if !a[k] {
				n++
			}
		}
		return n
	}
	was, will := union(others, before), union(others, after)
	if will > Quota && will > was {
		return UserError("自訂物品已達上限（每人 25 種）")
	}
	return nil
}
